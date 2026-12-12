import json

from hwassist.agent import Agent
from hwassist.config import Settings
from hwassist.llm import AssistantTurn, Backend, BackendError, RulesBackend, ToolCall
from hwassist.tools import Tool, ToolRegistry


class Scripted(Backend):
    """Plays back a fixed list of turns and records what it was sent."""
    def __init__(self, turns):
        self.turns, self.seen = list(turns), []

    def chat(self, system, messages, tools):
        self.seen.append((system, [dict(m) for m in messages], tools))
        return self.turns.pop(0)


def make_registry(counter=None):
    def mem(_):
        if counter is not None:
            counter.append(1)
        return {"status": "ok", "summary": "16 GB usable RAM"}
    return ToolRegistry([Tool("get_memory_usage", "ram", mem), Tool("get_gpu_info", "gpu",
                        lambda _: {"status": "ok", "summary": "Intel Iris Xe"})], Settings())


def test_tool_loop_returns_final_text_and_feeds_tool_result_back():
    b = Scripted([AssistantTurn(tool_calls=[ToolCall("1", "get_memory_usage", {})]),
                  AssistantTurn(text="You have 16 GB.")])
    agent = Agent(b, make_registry())
    assert agent.ask("How much RAM?") == "You have 16 GB."
    tool_msgs = [m for m in b.seen[1][1] if m["role"] == "tool"]
    assert json.loads(tool_msgs[0]["content"])["summary"] == "16 GB usable RAM"


def test_hallucinated_tool_name_is_rejected_and_model_can_recover():
    b = Scripted([AssistantTurn(tool_calls=[ToolCall("1", "run_shell", {"cmd": "rm -rf /"})]),
                  AssistantTurn(text="Sorry, I can't do that.")])
    agent = Agent(b, make_registry())
    assert "can't" in agent.ask("delete everything")
    err = json.loads([m for m in b.seen[1][1] if m["role"] == "tool"][0]["content"])
    assert err["error"] == "unknown_tool"


def test_follow_up_keeps_context_and_tool_results_are_cached():
    calls = []
    b = Scripted([AssistantTurn(tool_calls=[ToolCall("1", "get_memory_usage", {})]),
                  AssistantTurn(text="16 GB."),
                  AssistantTurn(tool_calls=[ToolCall("2", "get_memory_usage", {}),
                                            ToolCall("3", "get_gpu_info", {})]),
                  AssistantTurn(text="Still 16 GB; GPU is Intel Iris Xe.")])
    reg = make_registry(calls)
    agent = Agent(b, reg)
    agent.ask("How much RAM?")
    agent.ask("and what about the GPU?")
    assert len(calls) == 1  # the second memory call was served from cache
    assert any(m["content"] == "How much RAM?" for m in b.seen[2][1])  # history carried over


def test_step_limit_prevents_infinite_tool_loops():
    loop = [AssistantTurn(tool_calls=[ToolCall(str(i), "get_gpu_info", {})]) for i in range(20)]
    agent = Agent(Scripted(loop), make_registry(), Settings(max_agent_steps=3))
    assert "wasn't able to finish" in agent.ask("loop forever")


def test_backend_error_is_reported_not_raised():
    class Down(Backend):
        def chat(self, *a):
            raise BackendError("Cannot reach Ollama")
    agent = Agent(Down(), make_registry())
    assert "Cannot reach Ollama" in agent.ask("hi")
    assert agent.messages == []  # the unanswered question was not left dangling


def test_history_is_trimmed_without_orphaning_tool_messages():
    b = Scripted([AssistantTurn(text="ok")] * 30)
    agent = Agent(b, make_registry(), Settings(max_history_messages=6))
    for i in range(10):
        agent.ask(f"q{i}")
    assert agent.messages[0]["role"] == "user" and len(agent.messages) <= 7


def test_system_prompt_lists_unavailable_tools():
    reg = ToolRegistry([Tool("get_memory_slots", "slots", lambda _: {}, is_available=lambda: False,
                             unavailable_reason="`dmidecode` is not installed")], Settings())
    agent = Agent(Scripted([]), reg)
    assert "NOT AVAILABLE" in agent.system and "dmidecode" in agent.system


def test_rules_backend_end_to_end():
    agent = Agent(RulesBackend(), make_registry())
    assert "16 GB usable RAM" in agent.ask("how much ram do i have")
    assert "can answer questions" in agent.ask("what's the weather")
