from dataclasses import replace

from mobe.core.edge.adapters.harness.python_worker.binding import WorkerBinding
from mobe.core.runtime.agent.home.environment import ChildEnvironmentLaunch, CompleteChildEnvironment
from mobe.core.runtime.ports import DecisionModelExecution


MODEL = "typesafe/jev-latest"
BINDING = WorkerBinding(MODEL, (MODEL, "typesafe/jev-preview"), "http://127.0.0.1:9", "synthetic-gateway")


def bound_spec(spec):
    return replace(spec, model=MODEL, model_binding={"bindingRef": "decision-test", "bindingRevision": 1})


def child_launch(environment, url=BINDING.url):
    return ChildEnvironmentLaunch(
        CompleteChildEnvironment(tuple(environment.items())), "agent:test:node:worker",
        model_execution=DecisionModelExecution(MODEL, url, BINDING.models, BINDING.key),
    )
