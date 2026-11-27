from pathlib import Path

from codeagent.chat import Chat
from codeagent.records import Mode, RunStatus

from .bench import make_bench
from .support import call, final, reply


class Script:
    """Feeds the chat prepared lines; EOFError when they run out, like Ctrl-D."""

    def __init__(self, *lines: str) -> None:
        self.lines = list(lines)
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.lines:
            raise EOFError
        return self.lines.pop(0)


def chat(tmp_path: Path, steps, *lines: str, mode: Mode = Mode.SAFE):
    bench, _ = make_bench(tmp_path, steps)
    agent = bench.agent(bench.session(mode=mode))
    output: list[str] = []
    script = Script(*lines)
    Chat(bench, agent, read=script, write=output.append).loop()
    return bench, agent, script, output


def test_task_approval_follow_up_stats_and_exit(tmp_path: Path) -> None:
    steps = [reply(call("c1", "write_file", path="a.txt", content="1")), final("written"), final("it holds 1")]
    bench, agent, script, output = chat(tmp_path, steps, "write a.txt", "y", "what is in it?", "/stats", "/exit")
    runs = bench.sessions.run_ids(agent.session.id)
    assert len(runs) == 2 and all(bench.store.run(run).status is RunStatus.COMPLETED for run in runs)
    assert any(prompt.startswith("approve write_file") for prompt in script.prompts)
    assert any(line.startswith("runs: 2") for line in output)
    bench.close()


def test_eof_at_the_approval_prompt_keeps_the_decision_for_later(tmp_path: Path) -> None:
    steps = [reply(call("c1", "write_file", path="a.txt", content="1")), final("written")]
    bench, agent, _, output = chat(tmp_path, steps, "write a.txt")
    assert agent.last_run().status is RunStatus.AWAITING_APPROVAL
    assert any("pending decision is saved" in line for line in output)
    reopened = bench.agent(bench.sessions.get(agent.session.id))
    Chat(bench, reopened, read=Script("y", "/exit"), write=output.append).loop()
    assert reopened.last_run().status is RunStatus.COMPLETED
    assert (bench.config.workspace / "a.txt").read_text() == "1"
    bench.close()


def test_an_interrupted_side_effect_is_resolved_before_the_next_message(tmp_path: Path) -> None:
    steps = [reply(call("c1", "write_file", path="a.txt", content="1")), final("done"), final("next")]
    bench, _ = make_bench(tmp_path, steps)
    agent = bench.agent(bench.session(mode=Mode.AUTO))
    original = agent._build

    def interrupt_after_write(*args, **kwargs):
        runtime = original(*args, **kwargs)

        def stop(call_):
            raise KeyboardInterrupt

        runtime._after_execute = stop
        return runtime

    agent._build = interrupt_after_write
    output: list[str] = []
    script = Script("write a.txt", "fail", "y")
    Chat(bench, agent, read=script, write=output.append).loop()
    run = bench.store.run(bench.sessions.run_ids(agent.session.id)[0])
    assert run.status is RunStatus.COMPLETED
    assert any("was cut short" in line for line in output)
    assert any("were these changes made by this action" in prompt for prompt in script.prompts)
    bench.close()


def test_a_saved_unsettled_run_is_settled_before_the_next_message(tmp_path: Path) -> None:
    steps = [reply(call("c1", "write_file", path="a.txt", content="1")), final("done"), final("second answer")]
    bench, _ = make_bench(tmp_path, steps)
    agent = bench.agent(bench.session(mode=Mode.SAFE))
    first = agent.send("write a.txt")
    assert first.pending is not None
    output: list[str] = []
    script = Script("hello again", "y", "/exit")
    chat = Chat(bench, agent, read=script, write=output.append)
    chat._message("hello again")
    runs = bench.sessions.run_ids(agent.session.id)
    assert bench.store.run(runs[0]).status is RunStatus.COMPLETED
    assert len(runs) == 2
    bench.close()
