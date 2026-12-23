//! Pause the real supervisor around the failure transition without holding a
//! cell lock or the GIL. The second pause keeps even a zero-delay Respawn
//! behind the control stop. The channel timeouts only bound broken tests.

use std::sync::mpsc::{channel, Receiver, Sender};

use super::*;
use pyo3::types::PyList;

const LIMIT: Duration = Duration::from_secs(5);

pub(crate) struct FailureGate {
    reached: Sender<()>,
    resume: Receiver<()>,
}

impl FailureGate {
    pub(crate) fn pause(&self) {
        self.reached.send(()).unwrap();
        self.resume.recv_timeout(LIMIT).unwrap();
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Order {
    FailureFirst,
    StopAccepted,
    StopConfirmed,
}

fn exercise(max_restarts: i64, order: Order) {
    let (reached, paused) = channel();
    let (resume, proceed) = channel();
    let (engine, cell, events) = Python::attach(|py| {
        let events = PyList::empty(py);
        let policies = HashMap::from([("state".into(), (max_restarts, 10.0, 0.0, 0.0, 0.0))]);
        let engine = Engine::new(
            py,
            policies,
            Some(1),
            events.getattr("append").unwrap().unbind(),
            py.get_type::<PyValueError>().into_any().unbind(),
        )
        .unwrap();
        *lock(&engine.inner.failure_gate) = Some(FailureGate {
            reached,
            resume: proceed,
        });
        let factory = py.eval(c"lambda: lambda cmd: 1 / 0", None, None).unwrap();
        let id = engine
            .spawn(
                py,
                "writer",
                factory.unbind(),
                2,
                "state",
                None,
                None,
                None,
                None,
            )
            .unwrap();
        let cell = engine.inner.cell_by_id(&id).unwrap();
        let err = engine.ask(py, &id, "writer", py.None(), 5.0).unwrap_err();
        assert!(err.is_instance_of::<ActorFailedError>(py));
        (engine, cell, events.unbind())
    });
    let stop = || lifecycle::stop_cell(&engine.inner, &cell, Instant::now() + LIMIT);
    paused.recv_timeout(LIMIT).unwrap();
    match order {
        Order::FailureFirst => (),
        Order::StopAccepted => lifecycle::accept_stop(&engine.inner, &cell),
        Order::StopConfirmed => assert!(stop()),
    }
    resume.send(()).unwrap();
    paused.recv_timeout(LIMIT).unwrap();
    if order == Order::FailureFirst {
        assert!(stop());
    }
    let state = lock(&cell.inner).state;
    resume.send(()).unwrap();

    let supervisor = SupervisorActor {
        engine: engine.inner.clone(),
    };
    let fired = SupervisorMsg::Respawn {
        cell_id: cell.id.clone(),
        generation: 1,
    };
    engine
        .inner
        .rt_block_on(supervisor.handle(engine.inner.supervisor_ref(), fired, &mut ()))
        .unwrap()
        .unwrap();
    let repeated = lifecycle::stop_cell(
        &engine.inner,
        &cell,
        Instant::now() + Duration::from_millis(50),
    );
    let reset = engine.reset(&cell.id, &cell.name);
    let shutdown = lifecycle::shutdown_engine(&engine.inner, 2.0);
    let kinds = Python::attach(|py| {
        events
            .bind(py)
            .iter()
            .map(|e| e.get_item(0).unwrap().extract::<String>().unwrap())
            .collect::<Vec<_>>()
    });
    assert!(
        repeated && shutdown,
        "{order:?} budget {max_restarts}: {state:?} {kinds:?}"
    );
    assert!(!reset);
    assert_eq!(state, CellState::Stopped);
    let inner = lock(&cell.inner);
    assert_eq!(inner.state, CellState::Stopped);
    assert!(inner.stop.requested && inner.stop.confirming);
    assert!(!inner.in_flight && !inner.respawning && inner.queue.is_empty());
    assert!(inner.pump.is_none() && inner.restart_timer.is_none());
    assert_eq!(inner.generation, 1);
    assert_eq!(
        inner.budget.len(),
        usize::from(order == Order::FailureFirst)
    );
    let expected = match order {
        Order::FailureFirst if max_restarts == 0 => {
            vec!["child_failed", "child_quarantined", "child_stopped"]
        }
        Order::FailureFirst => vec!["child_failed", "restart_scheduled", "child_stopped"],
        Order::StopAccepted => vec!["child_failed", "child_stopped"],
        Order::StopConfirmed => vec!["child_stopped", "child_failed"],
    };
    assert_eq!(kinds, expected);
}

#[test]
fn late_failure_preserves_confirmed_stop() {
    Python::initialize();
    for order in [
        Order::FailureFirst,
        Order::StopConfirmed,
        Order::StopAccepted,
    ] {
        for budget in [3, 0] {
            exercise(budget, order);
        }
    }
}
