from dataclasses import dataclass


@dataclass
class ErrorScenario:
    function_name: str
    error_type: str
    trigger_condition: str
    handling: str
    user_facing: bool


@dataclass
class StateMachineDef:
    entity: str
    states: list[str]
    transitions: list[dict]
    initial_state: str
    terminal_states: list[str]
