"""The names of reward scripts in the scripting engine."""


def reward_script_name(reward_script_id: str) -> str:
    """The name of the script of a reward script, i.e. of a script made with a reward trigger in the reward editor (e.g.
    in the keys of its stores). `reward_script_id` is the trigger's ID."""
    return f"reward-{reward_script_id}"
