//! The one engine supervisor (spec section 6.5, D2).
//!
//! Every serial engine actor is spawned `spawn_linked` to it. The machine is
//! composed from Ractor primitives only: `SupervisionEvent::ActorFailed`
//! drives the failure/budget/backoff logic, restart delays are Ractor
//! `send_after` messages carrying `(cell_id, generation)` (stale ones are
//! dropped by the generation fence of 5.3), and `ActorTerminated` is clean
//! stop cleanup. Pool actors are never supervised children (EFF-02).
//!
//! Decisions:
//! - CL-1: the failure that crosses the restart budget emits `child_failed`
//!   exactly like a restarting failure, then `child_quarantined` with the
//!   same code and detail, and no `restart_scheduled`; both paths share
//!   `emit_child_failed`.
//! - Stop acceptance and the failure decision serialize on CellInner. A
//!   late failure is diagnostic only. The supervisor can finish a self-stop
//!   because the failed executor has left the drain loop. Never wait for a
//!   concurrent confirmer or invoke a sink while holding the cell lock.
//! - A restart build never panics into this actor: `HandlerFactory::build`
//!   returns a caught panic as a `PanicException` error, which takes the
//!   row-4b path like any raising factory (E-9, SUP-06).

use std::sync::Arc;
use std::time::{Duration, Instant};

use mobe_core::{BudgetOutcome, CellState};
use pyo3::prelude::*;
use ractor::Actor;

use crate::cell::{lock, Cell, FailureInfo};
use crate::events::{emit, EventValues};
use crate::pump::{PumpActor, PumpArgs, WakeSignal};

pub(crate) enum SupervisorMsg {
    /// A restart-backoff delay elapsed for `(cell_id, generation)`.
    Respawn { cell_id: String, generation: u64 },
}

#[derive(Clone)]
pub(crate) struct SupervisorActor {
    pub engine: Arc<crate::engine::EngineInner>,
}

impl ractor::Actor for SupervisorActor {
    type Msg = SupervisorMsg;
    type State = ();
    type Arguments = ();

    async fn pre_start(
        &self,
        _myself: ractor::ActorRef<Self::Msg>,
        _args: Self::Arguments,
    ) -> Result<Self::State, ractor::ActorProcessingErr> {
        Ok(())
    }

    async fn handle(
        &self,
        _myself: ractor::ActorRef<Self::Msg>,
        message: Self::Msg,
        _state: &mut Self::State,
    ) -> Result<(), ractor::ActorProcessingErr> {
        let SupervisorMsg::Respawn {
            cell_id,
            generation,
        } = message;
        if let Some(cell) = self.engine.cell_by_id(&cell_id) {
            self.respawn(&cell, generation).await;
        }
        Ok(())
    }

    async fn handle_supervisor_evt(
        &self,
        _myself: ractor::ActorRef<Self::Msg>,
        message: ractor::SupervisionEvent,
        _state: &mut Self::State,
    ) -> Result<(), ractor::ActorProcessingErr> {
        match message {
            ractor::SupervisionEvent::ActorFailed(actor_cell, _err) => {
                let ractor_id = actor_cell.get_id();
                if let Some(cell) = self.engine.cell_for_ractor_id(ractor_id) {
                    self.engine.forget_pump(ractor_id);
                    #[cfg(test)]
                    let gate = lock(&self.engine.failure_gate).take();
                    #[cfg(test)]
                    if let Some(gate) = &gate {
                        gate.pause();
                    }
                    self.on_child_failure(&cell);
                    #[cfg(test)]
                    if let Some(gate) = gate {
                        gate.pause();
                    }
                }
            }
            ractor::SupervisionEvent::ActorTerminated(actor_cell, _last_state, _reason) => {
                self.engine.forget_pump(actor_cell.get_id());
            }
            _ => {}
        }
        Ok(())
    }
}

impl crate::engine::EngineInner {
    pub(crate) fn arm_restart(&self, cell: &Cell, generation: u64, delay: Duration) {
        let mut inner = lock(&cell.inner);
        if inner.restart_pending(generation) {
            let cell_id = cell.id.clone();
            inner.restart_timer =
                Some(
                    self.supervisor_ref()
                        .send_after(delay, move || SupervisorMsg::Respawn {
                            cell_id,
                            generation,
                        }),
                );
        }
    }
}

enum FailureAction {
    Stop,
    Quarantine(Vec<crate::cell::QueueEntry>),
    Restart(u64),
}

impl SupervisorActor {
    fn on_child_failure(&self, cell: &Arc<Cell>) {
        let (failure, action) = {
            let mut inner = lock(&cell.inner);
            let failure = match inner.failure.take() {
                Some(info) if info.generation == inner.generation => info,
                Some(_) | None => return,
            };
            let action = if inner.stop_requested() {
                FailureAction::Stop
            } else {
                match inner.budget.record(Instant::now()) {
                    BudgetOutcome::Quarantine => {
                        inner.state = CellState::Quarantined;
                        inner.last_quarantined_generation = Some(inner.generation);
                        inner.pump = None;
                        if let Some(handle) = inner.restart_timer.take() {
                            handle.abort();
                        }
                        FailureAction::Quarantine(inner.queue.drain(..).collect())
                    }
                    BudgetOutcome::Restart { attempt } => {
                        inner.state = CellState::RestartPending;
                        FailureAction::Restart(attempt)
                    }
                }
            };
            (failure, action)
        };
        if matches!(action, FailureAction::Stop) {
            cell.cv.notify_all();
        }
        if matches!(action, FailureAction::Quarantine(_)) {
            self.engine.timers.cancel_cell(&cell.id);
        }
        crate::gate::attach(|py| emit_child_failed(py, cell, &failure));
        match action {
            FailureAction::Stop => {
                crate::lifecycle::wait_stop_confirmation(&self.engine, cell, Instant::now());
            }
            FailureAction::Quarantine(items) => {
                self.quarantine(cell, failure, items);
            }
            FailureAction::Restart(attempt) => {
                self.schedule_restart(cell, failure.generation, attempt)
            }
        }
        cell.cv.notify_all();
        self.engine.notify_activity();
    }

    fn quarantine(
        &self,
        cell: &Arc<Cell>,
        failure: FailureInfo,
        items: Vec<crate::cell::QueueEntry>,
    ) {
        crate::gate::attach(|py| {
            let (code, detail) = failure.code_and_detail(py);
            if lock(&cell.inner).stop_requested() {
                return;
            }
            let generation = failure.generation;
            let (group, key) = cell
                .keyed()
                .map_or((None, None), |(g, k)| (Some(g), Some(k)));
            emit(
                py,
                &cell.sinks,
                EventValues {
                    kind: "child_quarantined",
                    actor_id: &cell.id,
                    name: &cell.name,
                    generation,
                    command: None,
                    command_type_override: None,
                    code: Some(code),
                    detail: Some(detail),
                    restart_delay: None,
                    group,
                    key,
                },
            );
        });
        crate::lifecycle::deliver_dead_letters(&cell.dead_letter_sink, items, "quarantined");
    }

    fn schedule_restart(&self, cell: &Arc<Cell>, generation: u64, attempt: u64) {
        let sample = lock(&self.engine.rng).sample01();
        let delay = mobe_core::restart_delay(&cell.policy, attempt, sample);
        crate::gate::attach(|py| {
            if !lock(&cell.inner).restart_pending(generation) {
                return;
            }
            let (group, key) = cell
                .keyed()
                .map_or((None, None), |(g, k)| (Some(g), Some(k)));
            emit(
                py,
                &cell.sinks,
                EventValues {
                    kind: "restart_scheduled",
                    actor_id: &cell.id,
                    name: &cell.name,
                    generation,
                    command: None,
                    command_type_override: None,
                    code: None,
                    detail: None,
                    restart_delay: Some(delay),
                    group,
                    key,
                },
            );
        });
        let delay = Duration::from_secs_f64(delay);
        self.engine
            .with_rt_enter(|| self.engine.arm_restart(cell, generation, delay));
    }

    /// Rows 4a/4b: the restart delay elapsed. Re-run the factory; on
    /// success bump the generation on re-entry into `running` and spawn a
    /// fresh pump; on failure treat as a child failure of the generation
    /// that failed to start (SUP-06): never a running actor without a
    /// handler.
    async fn respawn(&self, cell: &Arc<Cell>, generation: u64) {
        // Fence: only a still-pending restart of the same generation runs.
        {
            let mut inner = lock(&cell.inner);
            if !inner.restart_pending(generation) || inner.respawning {
                return;
            }
            inner.respawning = true;
            if let Some(handle) = inner.restart_timer.take() {
                handle.abort();
            }
        }

        let build = crate::gate::attach(|py| cell.factory.build(py));

        match build {
            Ok(handler) => {
                let engine = self.engine.clone();
                let spawn_cell = cell.clone();
                let supervisor = engine.supervisor_cell();
                let spawn_actor = PumpActor {
                    cell: spawn_cell.clone(),
                    engine: engine.clone(),
                };
                let wake = Arc::new(WakeSignal::new());
                let spawn_result = PumpActor::spawn_linked(
                    None,
                    spawn_actor,
                    PumpArgs {
                        handler,
                        wake: wake.clone(),
                    },
                    supervisor,
                )
                .await;
                match spawn_result {
                    Ok((pump_ref, _handle)) => {
                        let accepted = {
                            let mut inner = lock(&cell.inner);
                            if !inner.restart_pending(generation) {
                                inner.respawning = false;
                                false
                            } else {
                                inner.generation += 1;
                                inner.last_quarantined_generation = None;
                                inner.state = CellState::Running;
                                inner.pump = Some(pump_ref.clone());
                                engine.remember_pump(pump_ref.get_id(), cell.clone());
                                true
                            }
                        };
                        if !accepted {
                            pump_ref.stop(None);
                            cell.cv.notify_all();
                            engine.notify_activity();
                            return;
                        }
                        crate::gate::attach(|py| {
                            let generation = lock(&cell.inner).generation;
                            let (group, key) = cell
                                .keyed()
                                .map_or((None, None), |(g, k)| (Some(g), Some(k)));
                            emit(
                                py,
                                &cell.sinks,
                                EventValues {
                                    kind: "child_restarted",
                                    actor_id: &cell.id,
                                    name: &cell.name,
                                    generation,
                                    command: None,
                                    command_type_override: None,
                                    code: None,
                                    detail: None,
                                    restart_delay: None,
                                    group,
                                    key,
                                },
                            );
                        });
                        {
                            let mut inner = lock(&cell.inner);
                            inner.respawning = false;
                            if inner.state != CellState::Stopped {
                                inner.wake = Some(wake);
                            }
                        }
                        cell.wake();
                        cell.cv.notify_all();
                        engine.notify_activity();
                    }
                    Err(err) => {
                        // Ractor spawn failure is an engine-internal fault;
                        // route it through the same budget machinery as a
                        // restart-factory failure so the actor can never be
                        // lost silently.
                        let failure = FailureInfo {
                            generation,
                            command: None,
                            exception: None,
                            panic_text: Some(format!("pump spawn failed: {err}")),
                        };
                        {
                            let mut inner = lock(&cell.inner);
                            inner.respawning = false;
                            inner.failure = Some(failure);
                        }
                        self.on_child_failure(cell);
                    }
                }
            }
            Err(factory_err) => {
                // Row 4b: child failure of the generation that failed to
                // start; stays `restart_pending` (SUP-06).
                let failure = FailureInfo {
                    generation,
                    command: None,
                    exception: Some(factory_err),
                    panic_text: None,
                };
                {
                    let mut inner = lock(&cell.inner);
                    inner.respawning = false;
                    inner.failure = Some(failure);
                }
                self.on_child_failure(cell);
            }
        }
    }
}

/// `child_failed` for one supervised failure: code = exception type name
/// (or `PanicException`), detail = `str(exc)` (or the panic message),
/// command_type from the failed command (row 3) or None (row 4b), at the
/// generation that failed. Emitted before `restart_scheduled` or
/// `child_quarantined` (EVT-01, CL-1).
fn emit_child_failed(py: Python<'_>, cell: &Cell, failure: &FailureInfo) {
    let (code, detail) = failure.code_and_detail(py);
    let (group, key) = cell
        .keyed()
        .map_or((None, None), |(g, k)| (Some(g), Some(k)));
    emit(
        py,
        &cell.sinks,
        EventValues {
            kind: "child_failed",
            actor_id: &cell.id,
            name: &cell.name,
            generation: failure.generation,
            command: failure.command.as_ref(),
            command_type_override: None,
            code: Some(code),
            detail: Some(detail),
            restart_delay: None,
            group,
            key,
        },
    );
}
