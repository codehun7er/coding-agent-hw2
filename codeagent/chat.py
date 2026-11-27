import json
import shlex
from collections.abc import Callable

from . import doctor, stats
from .agent import Agent, Turn, model_name
from .console import ConsolePrinter
from .market.catalog import MarketError
from .market.cli import format_installed, format_listing
from .model import ModelError, OpenAIModel
from .policy import Violation
from .records import Mode, RunStatus
from .runtime import InvalidRequest, Resolution
from .sessions import describe
from .workbench import Workbench

PROMPT = "you> "

HELP = """Type a task or a follow-up question. Commands:
  /stats                 token and call statistics of this session
  /skills                skills found on disk, invalid ones and disabled ones
  /mcp                   MCP servers, their state and tools
  /tools                 tools offered to the model in this session
  /mode safe|auto        change the approval mode for the next messages
  /doctor [--llm]        analyse this session and suggest changes backed by its events
  /market check|list|search <words>|install <name>|rollback <name>
  /sessions              recent sessions; reopen one with: codeagent chat --session <id>
  /help                  this text
  /exit                  leave the chat (also Ctrl-D)"""

_YES = ("y", "yes", "д", "да")
_NO = ("", "n", "no", "н", "нет")


class Leave(Exception):
    """The user closed input while the chat was asking something; the pending decision stays saved."""


class Chat:
    """The interactive loop: each message becomes a run in one session, decisions are asked inline.

    Before every message the last run of the session must be settled: a pending approval is asked, an action cut
    short by Ctrl-C or a crash is resolved by the user, a blocked run is resumed or abandoned.
    """

    def __init__(
        self,
        bench: Workbench,
        agent: Agent,
        *,
        read: Callable[[str], str] = input,
        write: Callable[[str], None] = print,
    ) -> None:
        self.bench = bench
        self.agent = agent
        self._read = read
        self.write = write

    def loop(self) -> None:
        self.write(f"session {self.agent.session.id} ({self.agent.session.mode.value} mode). /help for commands.")
        try:
            self._settle()
            while True:
                try:
                    line = self._read(PROMPT).strip()
                except EOFError:
                    self.write("")
                    break
                except KeyboardInterrupt:
                    self.write("")
                    continue
                if line.startswith("/"):
                    if self._command(line) == "exit":
                        break
                elif line:
                    self._message(line)
        except Leave:
            self.write("\nleft the chat; the pending decision is saved for the next time this session opens")
        self.write(stats.render(stats.compute(self.agent.events.events())))

    def _message(self, text: str) -> None:
        try:
            self._settle()
            self._report(self.agent.send(text))
            self._settle()
        except KeyboardInterrupt:
            last = self.agent.last_run()
            if last is not None:
                self._report(self.agent.abort(last.id, "interrupted by the user"))
                self._settle()
        except (ModelError, InvalidRequest, RuntimeError, Violation) as error:
            self.write(f"error: {error}")
            last = self.agent.last_run()
            if last is not None and last.status is RunStatus.RUNNING:
                self.agent.abort(last.id, f"stopped after an error: {error}")

    def _settle(self) -> None:
        while (run := self.agent.last_run()) is not None:
            match run.status:
                case RunStatus.AWAITING_APPROVAL:
                    self._report(self._approval(Turn(run, self.agent.pending(run.id))))
                case RunStatus.UNCERTAIN:
                    self._report(self._interrupted(run.id))
                case RunStatus.BLOCKED:
                    self.write(f"[run] {run.id} is blocked: {run.note}")
                    answer = self._ask("resume after putting the files back? [y/N, N abandons the run] ")
                    if answer in _YES:
                        self._report(self.agent.resume(run.id))
                    else:
                        self._report(self.agent.abort(run.id, "the user abandoned the blocked run"))
                case RunStatus.RUNNING:
                    self.write(f"[run] {run.id} was cut short; continuing it from its saved state")
                    self._report(self.agent.resume(run.id))
                case RunStatus.AWAITING_PLAN:
                    self._report(self.agent.abort(run.id, "plan mode is not used in the chat"))
                case _:
                    return

    def _approval(self, turn: Turn) -> Turn:
        call = turn.pending
        arguments = json.dumps(call.parsed_arguments(), ensure_ascii=False)
        answer = self._ask(f"approve {call.name} {arguments[:300]}? [y/N or a reason to deny] ")
        if answer in _YES:
            return self.agent.decide(turn.run.id, approve=True)
        return self.agent.decide(turn.run.id, approve=False, reason="" if answer in _NO else answer)

    def _interrupted(self, run_id: str) -> Turn:
        interruption = self.agent.interruption(run_id)
        call = interruption.call
        self.write(f"[run] {call.name} {call.arguments[:200]} was cut short; its outcome is unknown")
        if interruption.drift.paths:
            self.write("files changed since it started:\n" + interruption.drift.text)
        allowed = {option.value for option in interruption.options}
        options = "/".join(option.value for option in interruption.options)
        choice = self._ask(f"what now? [{options}] ")
        while choice not in allowed:
            choice = self._ask(f"choose one of {options}: ")
        adopt = None
        if interruption.drift.paths:
            adopt = self._ask("were these changes made by this action? [y/N] ") in _YES
        return self.agent.resolve(run_id, Resolution(choice), adopt=adopt)

    def _report(self, turn: Turn) -> None:
        if turn.run.status not in (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.AWAITING_APPROVAL):
            self.write(f"[run] {turn.run.status}: {turn.run.note}")

    def _ask(self, prompt: str) -> str:
        try:
            return self._read(prompt).strip().lower()
        except EOFError:
            raise Leave from None

    def _command(self, line: str) -> str | None:
        name, *arguments = shlex.split(line)
        if name in ("/exit", "/quit"):
            return "exit"
        handler = {
            "/help": lambda: self.write(HELP),
            "/stats": lambda: self.write(stats.render(stats.compute(self.agent.events.events()))),
            "/skills": self._skills,
            "/mcp": self._mcp,
            "/tools": lambda: self.write("\n".join(f"  {tool}" for tool in self.agent.offered_tools())),
            "/mode": lambda: self._mode(arguments),
            "/doctor": lambda: self._doctor(arguments),
            "/market": lambda: self._market(arguments),
            "/sessions": self._sessions,
        }.get(name)
        if handler is None:
            self.write(f"unknown command {name}; /help lists commands")
        else:
            handler()
        return None

    def _skills(self) -> None:
        discovery = self.agent.discover()
        for skill in discovery.skills:
            self.write(f"  {skill.name} v{skill.version} [{skill.source}] {skill.description}")
        for name in discovery.disabled:
            self.write(f"  {name} (disabled in config)")
        for problem in discovery.problems:
            self.write(f"  invalid: {problem.path}: {problem.message}")
        for copy in discovery.shadowed:
            self.write(f"  not used: {copy.path} ({copy.message})")
        if not self.agent.session.skills_enabled:
            self.write("skills are turned off for this session")

    def _mcp(self) -> None:
        if self.bench.hub is None:
            self.write("MCP is turned off")
            return
        for status in self.bench.hub.statuses():
            self.write(f"  {status.name} [{status.state}] {status.transport}: {status.target}")
            if status.error:
                self.write(f"    error: {status.error}")
            for tool in status.tools:
                self.write(f"    {tool.name}: {tool.description.splitlines()[0] if tool.description else ''}")

    def _mode(self, arguments: list[str]) -> None:
        if not arguments or arguments[0] not in {mode.value for mode in Mode}:
            self.write(f"mode is {self.agent.session.mode.value}; use /mode safe or /mode auto")
            return
        self.agent.sessions.set_mode(self.agent.session.id, Mode(arguments[0]))
        self.agent.session = self.agent.sessions.get(self.agent.session.id)
        self.write(f"mode set to {arguments[0]}")

    def _doctor(self, arguments: list[str]) -> None:
        model = OpenAIModel(model_name(self.bench.config)) if "--llm" in arguments else None
        report = doctor.examine(self.agent.events.events(), model=model, log=self.agent.events)
        self.write(doctor.render(report))

    def _market(self, arguments: list[str]) -> None:
        market = self.bench.market
        if market is None:
            self.write("no marketplace is configured in agent.toml")
            return
        action, *rest = arguments or ["list"]
        try:
            if action == "check":
                self.bench.scheduler.check_now()
            elif action == "search":
                for item in market.search(" ".join(rest)):
                    self.write("  " + format_listing(item))
            elif action in ("install", "rollback") and not rest:
                self.write(f"usage: /market {action} <skill name>")
            elif action == "install":
                record = market.install(rest[0])
                self.write(f"installed {record.name} {record.version}; it is in the catalog from the next message")
            elif action == "rollback":
                record = market.rollback(rest[0])
                self.write(f"{record.name} is back at {record.version}")
            else:
                for _, record in sorted(market.library.installed().items()):
                    self.write("  " + format_installed(record))
        except MarketError as error:
            self.write(f"market error: {error}")

    def _sessions(self) -> None:
        for session in self.agent.sessions.recent(15):
            self.write("  " + describe(session, len(self.agent.sessions.run_ids(session.id))))


def run_chat(bench: Workbench, *, session_id: str | None, mode: Mode | None, skills: bool | None) -> int:
    session = bench.session(session_id, mode=mode, skills_enabled=skills)
    agent = bench.agent(session, subscribers=[ConsolePrinter()])
    try:
        Chat(bench, agent).loop()
    finally:
        bench.release(agent)
    return 0
