"""Tool-call execution — sequential and concurrent dispatch.

Both AIAgent methods (``_execute_tool_calls_sequential`` and
``_execute_tool_calls_concurrent``) live here as module-level
functions that take the parent ``AIAgent`` as their first argument.

``run_agent`` keeps thin wrappers so existing call sites work; tests
that patch ``run_agent._set_interrupt`` are honored because the
extracted functions reach back through the ``run_agent`` module via
``_ra()`` for that symbol.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import random
import threading
import time
from functools import wraps
from typing import Optional

from agent.display import (
    KawaiiSpinner,
    build_tool_preview as _build_tool_preview,
    get_cute_tool_message as _get_cute_tool_message_impl,
    get_tool_emoji as _get_tool_emoji,
    _detect_tool_failure,
)
from agent.tool_guardrails import ToolGuardrailDecision
from agent.tool_dispatch_helpers import (
    _is_destructive_command,
    _is_multimodal_tool_result,
    _multimodal_text_summary,
    _append_subdir_hint_to_multimodal,
    make_tool_result_message,
)
from agent.safe_print import safe_print
from agent.tool_attempts import (
    ToolAttemptWriteError,
    finish_tool_attempt,
    format_attempt_write_failure,
    managed_tool_attempt_call,
    start_tool_attempt,
    tool_attempt_context,
)
from tools.terminal_tool import (
    get_active_env,
)
from tools.thread_context import propagate_context_to_thread
from tools.tool_result_storage import (
    maybe_persist_tool_result,
    enforce_turn_budget,
)

logger = logging.getLogger(__name__)

# Maximum number of concurrent worker threads for parallel tool execution.


def _resolve_concurrent_batch_timeout():
    """Batch deadline for concurrent tool batches (G-02 / timeouts.tools.concurrent_batch).

    Unbounded by default — this matches historical behaviour exactly: the
    concurrent batch previously had NO timeout and relied on per-tool
    interrupt checks + the gateway inactivity monitor. Only an explicit
    ``timeouts.tools.concurrent_batch`` in config.yaml (or the legacy env
    var) bounds the batch; 0/negative = unbounded again.
    """
    try:
        from agent.deadline import resolve_timeout

        return resolve_timeout(
            "tools.concurrent_batch",
            default=None,
            env_var="INTELLECT_CONCURRENT_TOOL_TIMEOUT_S",
        )
    except Exception:
        return None


def _record_terminal_evidence(agent, function_args: dict, function_result: str) -> None:
    """HP-303d: record verification evidence for terminal commands.

    Only fires when the agent's verification gate is open AND the command
    is classifiable as a verification command.  Guardrail-rejected commands
    (no exit_code in result) are skipped.
    """
    if not agent._verification_enabled():
        return
    try:
        from agent.verification_evidence import record_evidence, classify_command
        import json as _json
        _data = _json.loads(function_result) if isinstance(function_result, str) else {}
        # Skip guardrail-rejected commands that never actually executed
        if "exit_code" not in _data:
            return
        _cmd = str(function_args.get("command", "")) if isinstance(function_args, dict) else ""
        _kind = classify_command(_cmd)
        if _kind:
            from intellect_constants import get_intellect_home
            record_evidence(
                db_path=str(get_intellect_home() / "state.db"),
                session_id=getattr(agent, "session_id", "") or "",
                kind=_kind,
                command=_cmd,
                exit_code=_data.get("exit_code"),
                output=_data.get("output", ""),
                passed=(_data.get("exit_code") == 0),
            )
    except Exception as _ve_err:
        logging.debug("verification evidence record failed: %s", _ve_err)


# Mirrors the constant in ``run_agent`` for tests/imports that look here.
_MAX_TOOL_WORKERS = 8


def _ra():
    """Lazy reference to ``run_agent`` so patches like ``run_agent._set_interrupt`` work."""
    import run_agent
    return run_agent


def _tool_search_scoped_names(agent) -> frozenset:
    """Return the deferrable tool names the session may invoke via tool_call.

    The Tool Search unwrap dispatches the underlying tool directly, bypassing
    the bridge branch (and its scope check) in
    ``model_tools.handle_function_call``. To keep a restricted-toolset session
    (subagent, kanban worker, curated gateway session) from reaching tools it
    was never granted, the unwrap validates the underlying name against this
    set: the deferrable subset of the session's own enabled/disabled toolset
    scope.

    Result is cached on the agent and refreshed when the tool registry's
    generation changes (e.g. an MCP server reconnects), so the common case is
    a dict lookup, not a full tool-defs rebuild on every tool call.
    """
    try:
        import model_tools
        from tools import tool_search as _ts
        from tools.registry import registry as _registry
    except Exception:
        return frozenset()

    enabled = getattr(agent, "enabled_toolsets", None)
    disabled = getattr(agent, "disabled_toolsets", None)
    cache_key = (
        getattr(_registry, "_generation", 0),
        frozenset(enabled) if enabled is not None else None,
        frozenset(disabled) if disabled is not None else None,
    )
    cached = getattr(agent, "_tool_search_scope_cache", None)
    if cached is not None and cached[0] == cache_key:
        return cached[1]
    try:
        scoped_defs = model_tools.get_tool_definitions(
            enabled_toolsets=enabled,
            disabled_toolsets=disabled,
            quiet_mode=True,
            skip_tool_search_assembly=True,
        ) or []
        names = _ts.scoped_deferrable_names(scoped_defs)
    except Exception:
        names = frozenset()
    try:
        agent._tool_search_scope_cache = (cache_key, names)
    except Exception:
        logger.debug('non-critical operation failed', exc_info=True)
    return names


# Agent-loop tools dispatched by the executor itself (or by
# ``agent_runtime_helpers._invoke_tool_body``) rather than the registry.
_AGENT_HANDLED_TOOL_NAMES = frozenset({
    "todo",
    "session_search",
    "memory",
    "message_agent",
    "clarify",
    "delegate_task",
})


def _is_attempt_recordable_tool_call(agent, function_name: str) -> bool:
    """Whether a top-level call is dispatchable enough to record an attempt.

    R-04 records attempts only for calls that can actually reach a handler.
    Unknown tool names and malformed Tool Search ``tool_call`` payloads are
    rejected by the dispatcher without running anything, so they must not
    leave a finished/error attempt row (manual: validation failure -> record
    nothing).  This predicate only suppresses attempt recording; the actual
    dispatch path and its error result are left untouched.
    """
    if not isinstance(function_name, str) or not function_name:
        return False
    try:
        from tools import tool_search as _ts
    except Exception:
        _ts = None
    if _ts is not None:
        if function_name == _ts.TOOL_CALL_NAME:
            # Valid tool_call bridges are unwrapped before this check; if the
            # bridge name is still present, resolution/validation failed.
            return False
        if function_name in (_ts.TOOL_SEARCH_NAME, _ts.TOOL_DESCRIBE_NAME):
            return True
    if function_name in _AGENT_HANDLED_TOOL_NAMES:
        return True
    try:
        valid_names = getattr(agent, "valid_tool_names", None)
        if valid_names and function_name in valid_names:
            return True
    except Exception:
        logger.debug('non-critical operation failed', exc_info=True)
    try:
        from tools.registry import registry
        if registry.get_entry(function_name) is not None:
            return True
    except Exception:
        logger.debug('non-critical operation failed', exc_info=True)
    try:
        context_names = getattr(agent, "_context_engine_tool_names", None)
        if context_names and function_name in context_names:
            return True
    except Exception:
        logger.debug('non-critical operation failed', exc_info=True)
    for manager_attr in ("_rag_manager", "_memory_manager"):
        try:
            manager = getattr(agent, manager_attr, None)
            if manager is not None and manager.has_tool(function_name):
                return True
        except Exception:
            logger.debug('non-critical operation failed', exc_info=True)
    return False


def _activate_tool_attempt_context(func):
    """Run an executor call inside the R-04 attempt ContextVar scope.

    This makes the active agent/session available to direct
    ``handle_function_call`` calls made by handlers (or execute_code RPC
    threads via ``propagate_context_to_thread``) while keeping the single
    ``execute_tool_calls_*`` entry point unchanged.
    """
    @wraps(func)
    def _wrapper(agent, *args, **kwargs):
        with tool_attempt_context(agent):
            return func(agent, *args, **kwargs)

    return _wrapper


@_activate_tool_attempt_context
def execute_tool_calls_concurrent(agent, assistant_message, messages: list, effective_task_id: str, api_call_count: int = 0) -> None:
    """Execute multiple tool calls concurrently using a thread pool.

    Results are collected in the original tool-call order and appended to
    messages so the API sees them in the expected sequence.
    """
    tool_calls = assistant_message.tool_calls
    num_tools = len(tool_calls)

    # ── Pre-flight: interrupt check ──────────────────────────────────
    if agent._interrupt_requested:
        safe_print(f"{agent.log_prefix}⚡ Interrupt: skipping {num_tools} tool call(s)")
        for tc in tool_calls:
            messages.append(make_tool_result_message(
                tc.function.name,
                f"[Tool execution cancelled — {tc.function.name} was skipped due to user interrupt]",
                tc.id,
            ))
        return

    # ── Parse args + pre-execution bookkeeping ───────────────────────
    parsed_calls = []  # list of (tool_call, function_name, function_args)
    _attempt_ids: list = []
    _attempt_failed_indices: set = set()
    for tool_call in tool_calls:
        function_name = tool_call.function.name

        try:
            function_args = json.loads(tool_call.function.arguments)
        except json.JSONDecodeError:
            function_args = {}
        if not isinstance(function_args, dict):
            function_args = {}

        # ── Tool Search unwrap ────────────────────────────────────────
        # When the model invokes the tool_call bridge, peel it open so
        # every downstream check (checkpointing, guardrails, plugin
        # pre-tool-call hooks, the display/activity feed, the post-call
        # callback) sees the underlying tool — not the bridge. This is
        # the OpenClaw lesson: hooks must observe the real tool name.
        #
        # The original tool_call entry on ``tool_call.function`` is left
        # untouched so the conversation transcript and the matching
        # tool_call_id are preserved exactly as the model emitted them.
        #
        # Scope gate: the unwrap dispatches the underlying tool directly
        # (bypassing the bridge branch in handle_function_call and its
        # scope check), so we enforce session toolset scope HERE. A tool
        # the session was not granted is rejected before any checkpoint,
        # hook, or dispatch fires.
        _ts_scope_block = None
        try:
            from tools import tool_search as _ts
            if function_name == _ts.TOOL_CALL_NAME:
                _underlying, _underlying_args, _err = _ts.resolve_underlying_call(function_args)
                if not _err and _underlying:
                    if _underlying in _tool_search_scoped_names(agent):
                        function_name = _underlying
                        function_args = _underlying_args
                        # Blind-call probe: a deferred tool's schema is
                        # invisible until tool_describe, so models routinely
                        # omit required args. Return the schema instead of
                        # dispatching into an opaque downstream failure
                        # (nearai/ironclaw#5149).
                        _probe_err = _ts.validate_deferred_call_args(_underlying, _underlying_args)
                        if _probe_err is not None:
                            _ts_scope_block = _probe_err
                    else:
                        _ts_scope_block = json.dumps({
                            "error": (
                                f"'{_underlying}' is not available in this session. "
                                "Use tool_search to find tools you can call."
                            ),
                        }, ensure_ascii=False)
        except Exception:
            logger.debug('non-critical operation failed', exc_info=True)

        # ── Block evaluation (BEFORE checkpoint preflight) ───────────
        # We must know whether the tool will execute before touching
        # checkpoint state (dedup slot, real snapshots).
        block_result = None
        blocked_by_guardrail = False
        if _ts_scope_block is not None:
            # Out-of-scope tool_call: reject before hooks/guardrails/dispatch.
            block_result = _ts_scope_block
        else:
            try:
                from intellect_cli.plugins import get_pre_tool_call_block_message
                block_message = get_pre_tool_call_block_message(
                    function_name, function_args, task_id=effective_task_id or "",
                )
            except Exception:
                block_message = None

            if block_message is not None:
                block_result = json.dumps({"error": block_message}, ensure_ascii=False)
            else:
                guardrail_decision = agent._tool_guardrails.before_call(function_name, function_args)
                if not guardrail_decision.allows_execution:
                    block_result = agent._guardrail_block_result(guardrail_decision)
                    blocked_by_guardrail = True

        # ── Attempt recording (BEFORE checkpoint / callbacks) ────────
        # R-04 fail-closed: for a persistent session the attempt row must be
        # durable before any checkpoint or callback side effect.  A write
        # failure turns the call into a not-started error block_result, so it
        # is excluded from checkpoint preflight, callbacks and worker
        # submission below.  Calls that cannot pass validation (unknown tool
        # names, malformed Tool Search bridge payloads) are not recorded at
        # all; they still dispatch and return the dispatcher's error below.
        tool_attempt_id = None
        if block_result is None and _is_attempt_recordable_tool_call(agent, function_name):
            try:
                tool_attempt_id = start_tool_attempt(
                    agent, getattr(tool_call, "id", None), function_name
                )
            except ToolAttemptWriteError:
                _attempt_failed_indices.add(len(parsed_calls))
                block_result = format_attempt_write_failure(function_name)
                logger.warning(
                    "tool %s not started: attempt record failed",
                    function_name,
                )

        # Reset nudge counters only when the call will actually execute.
        if block_result is None:
            if function_name == "memory":
                agent._turns_since_memory = 0
            elif function_name == "skill_manage":
                agent._iters_since_skill = 0

        parsed_calls.append((tool_call, function_name, function_args, block_result, blocked_by_guardrail))
        _attempt_ids.append(tool_attempt_id)

    # ── Checkpoint preflight (after attempts, before callbacks) ──────
    # Recording attempts for the whole batch first guarantees every attempt
    # row is durable before any checkpoint snapshot or callback runs.
    for _tc, function_name, function_args, block_result, _blocked_guardrail in parsed_calls:
        if block_result is not None:
            continue
        # Checkpoint for file-mutating tools
        if function_name in {"write_file", "patch"} and agent._checkpoint_mgr.enabled:
            try:
                file_path = function_args.get("path", "")
                if file_path:
                    work_dir = agent._checkpoint_mgr.get_working_dir_for_path(file_path)
                    agent._checkpoint_mgr.ensure_checkpoint(work_dir, f"before {function_name}")
            except Exception:
                logger.debug('non-critical operation failed', exc_info=True)

        # Checkpoint before destructive terminal commands
        if function_name == "terminal" and agent._checkpoint_mgr.enabled:
            try:
                cmd = function_args.get("command", "")
                if _is_destructive_command(cmd):
                    cwd = function_args.get("workdir") or os.getenv("TERMINAL_CWD", os.getcwd())
                    agent._checkpoint_mgr.ensure_checkpoint(
                        cwd, f"before terminal: {cmd[:60]}"
                    )
            except Exception:
                logger.debug('non-critical operation failed', exc_info=True)

    # ── Logging / callbacks ──────────────────────────────────────────
    tool_names_str = ", ".join(name for _, name, _, _, _ in parsed_calls)
    if not agent.quiet_mode:
        safe_print(f"  ⚡ Concurrent: {num_tools} tool calls — {tool_names_str}")
        for i, (tc, name, args, block_result, blocked_by_guardrail) in enumerate(parsed_calls, 1):
            args_str = json.dumps(args, ensure_ascii=False)
            if agent.verbose_logging:
                safe_print(f"  📞 Tool {i}: {name}({list(args.keys())})")
                safe_print(agent._wrap_verbose("Args: ", json.dumps(args, indent=2, ensure_ascii=False)))
            else:
                args_preview = args_str[:agent.log_prefix_chars] + "..." if len(args_str) > agent.log_prefix_chars else args_str
                safe_print(f"  📞 Tool {i}: {name}({list(args.keys())}) - {args_preview}")

    for tc, name, args, block_result, blocked_by_guardrail in parsed_calls:
        if block_result is not None:
            continue
        if agent.tool_progress_callback:
            try:
                preview = _build_tool_preview(name, args)
                agent.tool_progress_callback("tool.started", name, preview, args)
            except Exception as cb_err:
                logging.debug(f"Tool progress callback error: {cb_err}")

    for tc, name, args, block_result, blocked_by_guardrail in parsed_calls:
        if block_result is not None:
            continue
        if agent.tool_start_callback:
            try:
                agent.tool_start_callback(tc.id, name, args)
            except Exception as cb_err:
                logging.debug(f"Tool start callback error: {cb_err}")

    # ── Concurrent execution ─────────────────────────────────────────
    # Each slot holds (function_name, function_args, function_result, duration, error_flag, blocked_flag)
    # Invariant: blocked calls (plugin / guardrail / Tool Search scope or
    # probe) and attempt-write failures keep ``block_result`` set and are
    # never submitted to ``_run_tool`` below.  Attempts for runnable calls
    # were already recorded in the parse loop above.
    results = [None] * num_tools
    for i, (tc, name, args, block_result, blocked_by_guardrail) in enumerate(parsed_calls):
        if block_result is not None:
            results[i] = (name, args, block_result, 0.0, True, True)

    runnable_calls = [
        (i, tc, name, args, _attempt_ids[i])
        for i, (tc, name, args, block_result, blocked_by_guardrail) in enumerate(parsed_calls)
        if block_result is None
    ]
    runnable_names = [name for _, _, name, _, _ in runnable_calls]

    # Maps a submitted future to (call index, attempt id) so a future that is
    # cancelled before it ever starts can close its attempt as not_started.
    future_attempts = {}

    def _try_cancel_runnable_future(future):
        """Cancel a queued future and close its attempt as not_started.

        Only a future whose ``cancel()`` returns True is known to have never
        executed ``_run_tool``.  Its attempt row is finished with
        ``outcome='not_started'`` and committed immediately — it cannot have
        had side effects, so it must not be reported as possibly-started on
        resume.  Running futures keep the conservative two-phase semantics
        (``cancel()`` returns False; their handler still finishes the row).
        """
        if not future.cancel():
            return False
        info = future_attempts.get(future)
        if info is not None:
            _index, attempt_id = info
            if attempt_id:
                finish_tool_attempt(
                    agent,
                    attempt_id,
                    outcome="not_started",
                    committed=True,
                )
        return True

    # Set when the G-02 batch deadline fires mid-batch — post-processing
    # uses it to report abandoned tools with an explicit deadline message
    # instead of the generic "thread did not return" error.
    _batch_deadline_fired = False

    # Touch activity before launching workers so the gateway knows
    # we're executing tools (not stuck).  Attempt-write failures never set
    # activity or _current_tool.  Keep the legacy all-policy-blocked batch
    # activity unchanged.
    if runnable_names:
        _active_names_str = ", ".join(runnable_names)
        agent._current_tool = _active_names_str
        agent._touch_activity(
            f"executing {len(runnable_calls)} tools concurrently: {_active_names_str}"
        )
    elif parsed_calls and not _attempt_failed_indices:
        agent._current_tool = tool_names_str
        agent._touch_activity(f"executing {num_tools} tools concurrently: {tool_names_str}")

    def _run_tool(index, tool_call, function_name, function_args, tool_attempt_id):
        """Worker function executed in a thread."""
        # Register this worker tid so the agent can fan out an interrupt
        # to it — see AIAgent.interrupt().  Must happen first thing, and
        # must be paired with discard + clear in the finally block.
        _worker_tid = threading.current_thread().ident
        with agent._tool_worker_threads_lock:
            agent._tool_worker_threads.add(_worker_tid)
        # Race: if the agent was interrupted between fan-out (which
        # snapshotted an empty/earlier set) and our registration, apply
        # the interrupt to our own tid now so is_interrupted() inside
        # the tool returns True on the next poll.
        if agent._interrupt_requested:
            try:
                _ra()._set_interrupt(True, _worker_tid)
            except Exception:
                logger.debug('non-critical operation failed', exc_info=True)
        # Set the activity callback on THIS worker thread so
        # _wait_for_process (terminal commands) can fire heartbeats.
        # The callback is thread-local; the main thread's callback
        # is invisible to worker threads.
        try:
            from tools.environments.base import set_activity_callback
            set_activity_callback(agent._touch_activity)
        except Exception:
            logger.debug('non-critical operation failed', exc_info=True)
        # Approval/sudo callbacks (thread-local) and the agent turn's
        # ContextVars are propagated by propagate_context_to_thread() at the
        # submit site below (GHSA-qg5c-hvr5-hjgr, #13617).
        start = time.time()
        _attempt_outcome = "error"
        try:
            try:
                result = agent._invoke_tool(
                    function_name,
                    function_args,
                    effective_task_id,
                    tool_call.id,
                    messages=messages,
                    pre_tool_block_checked=True,
                )
            except Exception as tool_error:
                result = f"Error executing tool '{function_name}': {tool_error}"
                logger.error("_invoke_tool raised for %s: %s", function_name, tool_error, exc_info=True)
            duration = time.time() - start
            is_error, _ = _detect_tool_failure(function_name, result)
            _attempt_outcome = "error" if is_error else "success"
            if is_error:
                logger.info("tool %s failed (%.2fs): %s", function_name, duration, result[:200])
            else:
                logger.info("tool %s completed (%.2fs, %d chars)", function_name, duration, len(result))
            results[index] = (function_name, function_args, result, duration, is_error, False)
        finally:
            # Tear down worker-tid tracking.  Clear any interrupt bit we may
            # have set so the next task scheduled onto this recycled tid
            # starts with a clean slate.  This MUST be in a finally block
            # because BaseException subclasses (CancelledError, KeyboardInterrupt)
            # bypass ``except Exception`` and would otherwise leak the tid
            # into _interrupted_threads, poisoning the recycled thread.
            with agent._tool_worker_threads_lock:
                agent._tool_worker_threads.discard(_worker_tid)
            try:
                _ra()._set_interrupt(False, _worker_tid)
            except Exception:
                pass  # intentionally silent — cleanup/teardown path
            # Only finish when the worker actually produced a result.  If a
            # BaseException escaped ``_invoke_tool`` (or any step before the
            # result slot was written), the handler may have crashed mid-run;
            # leave the row ``started`` so resume recovery keeps reporting an
            # unknown outcome instead of committing a synthetic error result.
            if results[index] is not None:
                finish_tool_attempt(
                    agent, tool_attempt_id, outcome=_attempt_outcome, committed=False,
                )

    # Start spinner for CLI mode (skip when TUI handles tool progress)
    spinner = None
    if runnable_calls and agent._should_emit_quiet_tool_messages() and agent._should_start_quiet_spinner():
        face = random.choice(KawaiiSpinner.get_waiting_faces())
        spinner = KawaiiSpinner(f"{face} ⚡ running {num_tools} tools concurrently", spinner_type='dots', print_fn=agent._print_fn)
        spinner.start()

    try:
        futures = []
        if runnable_calls:
            max_workers = min(len(runnable_calls), _MAX_TOOL_WORKERS)
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
                for i, tc, name, args, tool_attempt_id in runnable_calls:
                    # Propagate the agent turn's ContextVars (e.g.
                    # _approval_session_key) AND thread-local approval/sudo
                    # callbacks into the worker thread; clears callbacks on exit.
                    f = executor.submit(
                        propagate_context_to_thread(_run_tool),
                        i, tc, name, args, tool_attempt_id,
                    )
                    futures.append(f)
                    future_attempts[f] = (i, tool_attempt_id)

                # Wait for all to complete with periodic heartbeats so the
                # gateway's inactivity monitor doesn't kill us during long
                # concurrent tool batches. Also check for user interrupts
                # so we don't block indefinitely when the user sends /stop
                # or a new message during concurrent tool execution.
                #
                # Batch deadline (G-02): unbounded by default — historical
                # behaviour — and only bounded when the operator configures
                # `timeouts.tools.concurrent_batch` (0/negative = unbounded).
                # Expiry cancels not-yet-started futures and abandons running
                # ones with a DeadlineExpired-style marker per tool.
                _batch_timeout = _resolve_concurrent_batch_timeout()
                _conc_start = time.time()
                _interrupt_logged = False
                while True:
                    done, not_done = concurrent.futures.wait(
                        futures, timeout=5.0,
                    )
                    if not not_done:
                        break

                    # Check for interrupt — the per-thread interrupt signal
                    # already causes individual tools (terminal, execute_code)
                    # to abort, but tools without interrupt checks (web_search,
                    # read_file) will run to completion. Cancel any futures
                    # that haven't started yet so we don't block on them.
                    if agent._interrupt_requested:
                        if not _interrupt_logged:
                            _interrupt_logged = True
                            agent._vprint(
                                f"{agent.log_prefix}⚡ Interrupt: cancelling "
                                f"{len(not_done)} pending concurrent tool(s)",
                                force=True,
                            )
                        for f in not_done:
                            _try_cancel_runnable_future(f)
                        # Give already-running tools a moment to notice the
                        # per-thread interrupt signal and exit gracefully.
                        concurrent.futures.wait(not_done, timeout=3.0)
                        break

                    if (
                        _batch_timeout is not None
                        and (time.time() - _conc_start) >= _batch_timeout
                    ):
                        # DeadlineExpired semantics (G-02): unstarted futures
                        # cancelled; running ones abandoned with a marker so
                        # results collection reports them as deadline-expired
                        # rather than silent cancellations.
                        logger.error(
                            "Concurrent tool batch exceeded "
                            "timeouts.tools.concurrent_batch (%.0fs) — "
                            "cancelling %d unstarted, abandoning %d running",
                            _batch_timeout,
                            sum(1 for f in not_done if not f.running()),
                            sum(1 for f in not_done if f.running()),
                        )
                        for f in not_done:
                            _try_cancel_runnable_future(f)
                        _batch_deadline_fired = True
                        break

                    _conc_elapsed = int(time.time() - _conc_start)
                    # Heartbeat every ~30s (6 × 5s poll intervals)
                    if _conc_elapsed > 0 and _conc_elapsed % 30 < 6:
                        _still_running = [
                            parsed_calls[futures.index(f)][1]
                            for f in not_done
                            if f in futures
                        ]
                        agent._touch_activity(
                            f"concurrent tools running ({_conc_elapsed}s, "
                            f"{len(not_done)} remaining: {', '.join(_still_running[:3])})"
                        )
    finally:
        if spinner:
            # Build a summary message for the spinner stop
            completed = sum(1 for r in results if r is not None)
            total_dur = sum(r[3] for r in results if r is not None)
            spinner.stop(f"⚡ {completed}/{num_tools} tools completed in {total_dur:.1f}s total")

    # ── Post-execution: display per-tool results ─────────────────────
    for i, (tc, name, args, block_result, blocked_by_guardrail) in enumerate(parsed_calls):
        r = results[i]
        blocked = False
        if r is None:
            # Tool was cancelled (interrupt / batch deadline) or thread
            # didn't return — the message must tell the model WHICH, because
            # "retry" is the right response to a deadline but not to an
            # interrupt, and a generic thread error invites blind retries.
            if agent._interrupt_requested:
                function_result = f"[Tool execution cancelled — {name} was skipped due to user interrupt]"
            elif _batch_deadline_fired:
                function_result = (
                    f"[Tool abandoned — the concurrent batch deadline "
                    f"(timeouts.tools.concurrent_batch) expired before {name} "
                    f"returned. Do not blindly retry; batch the remaining work "
                    f"differently or continue without it.]"
                )
            else:
                function_result = f"Error executing tool '{name}': thread did not return a result"
            tool_duration = 0.0
        else:
            function_name, function_args, function_result, tool_duration, is_error, blocked = r

            if not blocked:
                function_result = agent._append_guardrail_observation(
                    function_name,
                    function_args,
                    function_result,
                    failed=is_error,
                    tool_call_id=getattr(tc, "id", "") or "",
                )

            if is_error:
                _err_text = _multimodal_text_summary(function_result)
                result_preview = _err_text[:200] if len(_err_text) > 200 else _err_text
                logger.warning("Tool %s returned error (%.2fs): %s", function_name, tool_duration, result_preview)

            # Track file-mutation outcome for the turn-end verifier.
            # `blocked` calls never actually ran — don't let a guardrail
            # block count as either a failure or a success.
            if not blocked:
                try:
                    agent._record_file_mutation_result(
                        function_name, function_args, function_result, is_error,
                    )
                except Exception as _ver_err:
                    logging.debug("file-mutation verifier record failed: %s", _ver_err)

                # HP-303d: record verification evidence for terminal commands
                if function_name == "terminal":
                    _record_terminal_evidence(agent, function_args, function_result)

            if not blocked and agent.tool_progress_callback:
                try:
                    agent.tool_progress_callback(
                        "tool.completed", function_name, None, None,
                        duration=tool_duration, is_error=is_error,
                        result=function_result,
                    )
                except Exception as cb_err:
                    logging.debug(f"Tool progress callback error: {cb_err}")

            if agent.verbose_logging:
                logging.debug(f"Tool {function_name} completed in {tool_duration:.2f}s")
                logging.debug(f"Tool result ({len(function_result)} chars): {function_result}")

        # Print cute message per tool
        if agent._should_emit_quiet_tool_messages():
            cute_msg = _get_cute_tool_message_impl(name, args, tool_duration, result=function_result)
            agent._safe_print(f"  {cute_msg}")
        elif not agent.quiet_mode:
            _preview_str = _multimodal_text_summary(function_result)
            if agent.verbose_logging:
                safe_print(f"  ✅ Tool {i+1} completed in {tool_duration:.2f}s")
                safe_print(agent._wrap_verbose("Result: ", _preview_str))
            else:
                response_preview = _preview_str[:agent.log_prefix_chars] + "..." if len(_preview_str) > agent.log_prefix_chars else _preview_str
                safe_print(f"  ✅ Tool {i+1} completed in {tool_duration:.2f}s - {response_preview}")

        # Attempt-write failures never started: leave activity/_current_tool
        # untouched (they were never set for this call).
        if i not in _attempt_failed_indices:
            agent._current_tool = None
            agent._touch_activity(f"tool completed: {name} ({tool_duration:.1f}s)")

        if not blocked and agent.tool_complete_callback:
            try:
                agent.tool_complete_callback(tc.id, name, args, function_result)
            except Exception as cb_err:
                logging.debug(f"Tool complete callback error: {cb_err}")

        function_result = maybe_persist_tool_result(
            content=function_result,
            tool_name=name,
            tool_use_id=tc.id,
            env=get_active_env(effective_task_id),
        ) if not _is_multimodal_tool_result(function_result) else function_result

        subdir_hints = agent._subdirectory_hints.check_tool_call(name, args)
        if subdir_hints:
            if _is_multimodal_tool_result(function_result):
                # Append the hint to the text summary part so the model
                # still sees it; don't touch the image blocks.
                _append_subdir_hint_to_multimodal(function_result, subdir_hints)
            else:
                function_result += subdir_hints

        # Unwrap _multimodal dicts to an OpenAI-style content list so any
        # vision-capable provider receives [{type:text},{type:image_url}]
        # rather than a raw Python dict.  The Anthropic adapter already
        # accepts content lists; vision-capable OpenAI-compatible servers
        # (mlx-vlm, GPT-4o, …) accept image_url in tool messages natively.
        # Text-only servers get a string-safe fallback here so a rejected
        # image tool result never poisons canonical session history.
        # String results pass through unchanged.
        _tool_content = agent._tool_result_content_for_active_model(name, function_result)
        messages.append(make_tool_result_message(name, _tool_content, tc.id))

        # ── Per-tool /steer drain ───────────────────────────────────
        # Same as the sequential path: drain between each collected
        # result so the steer lands as early as possible.
        agent._apply_pending_steer_to_tool_results(messages, 1)

    # ── Per-turn aggregate budget enforcement ─────────────────────────
    num_tools = len(parsed_calls)
    if num_tools > 0:
        turn_tool_msgs = messages[-num_tools:]
        enforce_turn_budget(turn_tool_msgs, env=get_active_env(effective_task_id))

    # ── /steer injection ──────────────────────────────────────────────
    # Append any pending user steer text to the last tool result so the
    # agent sees it on its next iteration. Runs AFTER budget enforcement
    # so the steer marker is never truncated. See steer() for details.
    if num_tools > 0:
        agent._apply_pending_steer_to_tool_results(messages, num_tools)



@_activate_tool_attempt_context
def execute_tool_calls_sequential(agent, assistant_message, messages: list, effective_task_id: str, api_call_count: int = 0) -> None:
    """Execute tool calls sequentially (original behavior). Used for single calls or interactive tools."""
    for i, tool_call in enumerate(assistant_message.tool_calls, 1):
        # SAFETY: check interrupt BEFORE starting each tool.
        # If the user sent "stop" during a previous tool's execution,
        # do NOT start any more tools -- skip them all immediately.
        if agent._interrupt_requested:
            remaining_calls = assistant_message.tool_calls[i-1:]
            if remaining_calls:
                agent._vprint(f"{agent.log_prefix}⚡ Interrupt: skipping {len(remaining_calls)} tool call(s)", force=True)
            for skipped_tc in remaining_calls:
                skipped_name = skipped_tc.function.name
                skip_msg = {
                    "role": "tool",
                    "name": skipped_name,
                    "content": f"[Tool execution cancelled — {skipped_name} was skipped due to user interrupt]",
                    "tool_call_id": skipped_tc.id,
                }
                messages.append(skip_msg)
            break

        function_name = tool_call.function.name

        try:
            function_args = json.loads(tool_call.function.arguments)
        except json.JSONDecodeError as e:
            logger.warning(f"Unexpected JSON error after validation: {e}")
            function_args = {}
        if not isinstance(function_args, dict):
            function_args = {}

        # Tool Search unwrap — see execute_tool_calls_concurrent for full
        # rationale, including the scope gate (the unwrap dispatches the
        # underlying tool directly, so session toolset scope is enforced here).
        _ts_scope_block: Optional[str] = None
        _ts_probe_result: Optional[str] = None
        try:
            from tools import tool_search as _ts
            if function_name == _ts.TOOL_CALL_NAME:
                _underlying, _underlying_args, _err = _ts.resolve_underlying_call(function_args)
                if not _err and _underlying:
                    if _underlying in _tool_search_scoped_names(agent):
                        function_name = _underlying
                        function_args = _underlying_args
                        # Blind-call probe — matches the concurrent path.
                        _probe_err = _ts.validate_deferred_call_args(_underlying, _underlying_args)
                        if _probe_err is not None:
                            _ts_probe_result = _probe_err
                    else:
                        _ts_scope_block = (
                            f"'{_underlying}' is not available in this session. "
                            "Use tool_search to find tools you can call."
                        )
        except Exception:
            logger.debug('non-critical operation failed', exc_info=True)

        # Check plugin hooks for a block directive before executing.
        _block_msg: Optional[str] = None
        if _ts_scope_block is not None:
            _block_msg = _ts_scope_block
        else:
            try:
                from intellect_cli.plugins import get_pre_tool_call_block_message
                _block_msg = get_pre_tool_call_block_message(
                    function_name, function_args, task_id=effective_task_id or "",
                )
            except Exception:
                logger.debug('non-critical operation failed', exc_info=True)

        _guardrail_block_decision: ToolGuardrailDecision | None = None
        if _block_msg is None:
            guardrail_decision = agent._tool_guardrails.before_call(function_name, function_args)
            if not guardrail_decision.allows_execution:
                _guardrail_block_decision = guardrail_decision

        _execution_blocked = (
            _block_msg is not None
            or _guardrail_block_decision is not None
            or _ts_probe_result is not None
        )
        # Invariant: plugin blocks, guardrail blocks and Tool Search probes
        # never execute, so they must never write a tool_attempts row.
        # R-04 fail-closed: for a runnable call, record the attempt row
        # BEFORE any nudge-counter, callback, checkpoint, or activity side
        # effect.  No persistent session returns None (legacy execute without
        # record); a write failure marks the call not-started and skips every
        # downstream side effect and dispatch branch.  Calls that cannot pass
        # validation (unknown tool names, malformed Tool Search bridge
        # payloads) are not recorded; they still dispatch and return the
        # dispatcher's error below.
        _tool_attempt_id = None
        _attempt_write_failed = False
        if not _execution_blocked and _is_attempt_recordable_tool_call(agent, function_name):
            try:
                _tool_attempt_id = start_tool_attempt(
                    agent, getattr(tool_call, "id", None), function_name
                )
            except ToolAttemptWriteError:
                _attempt_write_failed = True
                # Treat the not-started call like a blocked one for all
                # downstream bookkeeping (counters, callbacks, checkpointing,
                # activity, guardrail observation, verifier, completion hooks).
                _execution_blocked = True
                logger.warning(
                    "tool %s not started: attempt record failed",
                    function_name,
                )

        if _execution_blocked:
            # Tool blocked by policy/probe or not started — skip counters,
            # callbacks, checkpointing, activity mutation, and real execution.
            pass
        # Reset nudge counters when the relevant tool is actually used
        elif function_name == "memory":
            agent._turns_since_memory = 0
        elif function_name == "skill_manage":
            agent._iters_since_skill = 0

        if not agent.quiet_mode:
            args_str = json.dumps(function_args, ensure_ascii=False)
            if agent.verbose_logging:
                safe_print(f"  📞 Tool {i}: {function_name}({list(function_args.keys())})")
                safe_print(agent._wrap_verbose("Args: ", json.dumps(function_args, indent=2, ensure_ascii=False)))
            else:
                args_preview = args_str[:agent.log_prefix_chars] + "..." if len(args_str) > agent.log_prefix_chars else args_str
                safe_print(f"  📞 Tool {i}: {function_name}({list(function_args.keys())}) - {args_preview}")

        if not _execution_blocked:
            agent._current_tool = function_name
            agent._touch_activity(f"executing tool: {function_name}")

        # Set activity callback for long-running tool execution (terminal
        # commands, etc.) so the gateway's inactivity monitor doesn't kill
        # the agent while a command is running.
        if not _execution_blocked:
            try:
                from tools.environments.base import set_activity_callback
                set_activity_callback(agent._touch_activity)
            except Exception:
                logger.debug('non-critical operation failed', exc_info=True)

        if not _execution_blocked and agent.tool_progress_callback:
            try:
                preview = _build_tool_preview(function_name, function_args)
                agent.tool_progress_callback("tool.started", function_name, preview, function_args)
            except Exception as cb_err:
                logging.debug(f"Tool progress callback error: {cb_err}")

        if not _execution_blocked and agent.tool_start_callback:
            try:
                agent.tool_start_callback(tool_call.id, function_name, function_args)
            except Exception as cb_err:
                logging.debug(f"Tool start callback error: {cb_err}")

        # Checkpoint: snapshot working dir before file-mutating tools
        if not _execution_blocked and function_name in {"write_file", "patch"} and agent._checkpoint_mgr.enabled:
            try:
                file_path = function_args.get("path", "")
                if file_path:
                    work_dir = agent._checkpoint_mgr.get_working_dir_for_path(file_path)
                    agent._checkpoint_mgr.ensure_checkpoint(
                        work_dir, f"before {function_name}"
                    )
            except Exception:
                # never block tool execution
                logger.debug('non-critical operation failed', exc_info=True)

        # Checkpoint before destructive terminal commands
        if not _execution_blocked and function_name == "terminal" and agent._checkpoint_mgr.enabled:
            try:
                cmd = function_args.get("command", "")
                if _is_destructive_command(cmd):
                    cwd = function_args.get("workdir") or os.getenv("TERMINAL_CWD", os.getcwd())
                    agent._checkpoint_mgr.ensure_checkpoint(
                        cwd, f"before terminal: {cmd[:60]}"
                    )
            except Exception:
                # never block tool execution
                logger.debug('non-critical operation failed', exc_info=True)

        tool_start_time = time.time()

        if _attempt_write_failed:
            # Fail-closed (R-04): skip every dispatch branch below
            # (handle_function_call and the agent-level handlers) and return a
            # generic "tool not started" JSON error without leaking internals.
            function_result = format_attempt_write_failure(function_name)
            tool_duration = 0.0
        elif _ts_probe_result is not None:
            # Blind-call probe: return the schema verbatim (already a JSON
            # tool result) instead of executing with missing required args.
            function_result = _ts_probe_result
            tool_duration = 0.0
        elif _block_msg is not None:
            # Tool blocked by plugin policy — return error without executing.
            function_result = json.dumps({"error": _block_msg}, ensure_ascii=False)
            tool_duration = 0.0
        elif _guardrail_block_decision is not None:
            # Tool blocked by tool-loop guardrail — synthesize exactly one
            # tool result for the original tool_call_id without executing.
            function_result = agent._guardrail_block_result(_guardrail_block_decision)
            tool_duration = 0.0
        elif function_name == "todo":
            from tools.todo_tool import todo_tool as _todo_tool
            function_result = _todo_tool(
                todos=function_args.get("todos"),
                merge=function_args.get("merge", False),
                store=agent._todo_store,
            )
            tool_duration = time.time() - tool_start_time
            if agent._should_emit_quiet_tool_messages():
                agent._vprint(f"  {_get_cute_tool_message_impl('todo', function_args, tool_duration, result=function_result)}")
        elif function_name == "session_search":
            session_db = agent._get_session_db_for_recall()
            if not session_db:
                from intellect_state import format_session_db_unavailable
                function_result = json.dumps({"success": False, "error": format_session_db_unavailable()})
            else:
                from tools.session_search_tool import session_search as _session_search
                function_result = _session_search(
                    query=function_args.get("query", ""),
                    role_filter=function_args.get("role_filter"),
                    limit=function_args.get("limit", 3),
                    session_id=function_args.get("session_id"),
                    around_message_id=function_args.get("around_message_id"),
                    window=function_args.get("window", 5),
                    sort=function_args.get("sort"),
                    db=session_db,
                    current_session_id=agent.session_id,
                )
            tool_duration = time.time() - tool_start_time
            if agent._should_emit_quiet_tool_messages():
                agent._vprint(f"  {_get_cute_tool_message_impl('session_search', function_args, tool_duration, result=function_result)}")
        elif function_name == "memory":
            target = function_args.get("target", "memory")
            batch_ops = function_args.get("operations")
            from tools.memory_tool import (
                memory_tool as _memory_tool,
                notify_memory_provider_writes as _notify_memory_provider_writes,
            )
            function_result = _memory_tool(
                action=function_args.get("action"),
                target=target,
                content=function_args.get("content"),
                old_text=function_args.get("old_text"),
                operations=batch_ops,
                store=agent._memory_store,
            )
            # Bridge: notify external memory providers of committed changes only
            # (failed/refused/staged results and unchanged adds are skipped).
            if agent._memory_manager:
                try:
                    _notify_memory_provider_writes(
                        agent._memory_manager,
                        agent._memory_store,
                        function_result,
                        function_args,
                        build_metadata=lambda: agent._build_memory_write_metadata(
                            task_id=effective_task_id,
                            tool_call_id=getattr(tool_call, "id", None),
                        ),
                    )
                except Exception:
                    logger.debug('non-critical operation failed', exc_info=True)
            tool_duration = time.time() - tool_start_time
            if agent._should_emit_quiet_tool_messages():
                agent._vprint(f"  {_get_cute_tool_message_impl('memory', function_args, tool_duration, result=function_result)}")
        elif function_name == "message_agent":
            # Bot Mode (B2-2): double title-gate lives in the handler.
            from tools.bot_mode_dm import handle_message_agent_call

            function_result = handle_message_agent_call(agent, function_args)
            tool_duration = time.time() - tool_start_time
            if agent._should_emit_quiet_tool_messages():
                agent._vprint(f"  {_get_cute_tool_message_impl('message_agent', function_args, tool_duration, result=function_result)}")
        elif function_name == "clarify":
            from tools.clarify_tool import clarify_tool as _clarify_tool
            function_result = _clarify_tool(
                question=function_args.get("question", ""),
                choices=function_args.get("choices"),
                callback=agent.clarify_callback,
            )
            tool_duration = time.time() - tool_start_time
            if agent._should_emit_quiet_tool_messages():
                agent._vprint(f"  {_get_cute_tool_message_impl('clarify', function_args, tool_duration, result=function_result)}")
        elif function_name == "delegate_task":
            tasks_arg = function_args.get("tasks")
            if tasks_arg and isinstance(tasks_arg, list):
                spinner_label = f"🔀 delegating {len(tasks_arg)} tasks · (/agents to monitor)"
            else:
                goal_preview = (function_args.get("goal") or "")[:30]
                spinner_label = (
                    f"🔀 {goal_preview} · (/agents to monitor)"
                    if goal_preview
                    else "🔀 delegating · (/agents to monitor)"
                )
            spinner = None
            if agent._should_emit_quiet_tool_messages() and agent._should_start_quiet_spinner():
                face = random.choice(KawaiiSpinner.get_waiting_faces())
                spinner = KawaiiSpinner(f"{face} {spinner_label}", spinner_type='dots', print_fn=agent._print_fn)
                spinner.start()
            agent._delegate_spinner = spinner
            _delegate_result = None
            try:
                function_result = agent._dispatch_delegate_task(function_args)
                _delegate_result = function_result
            finally:
                agent._delegate_spinner = None
                tool_duration = time.time() - tool_start_time
                cute_msg = _get_cute_tool_message_impl('delegate_task', function_args, tool_duration, result=_delegate_result)
                if spinner:
                    spinner.stop(cute_msg)
                elif agent._should_emit_quiet_tool_messages():
                    agent._vprint(f"  {cute_msg}")
        elif agent._context_engine_tool_names and function_name in agent._context_engine_tool_names:
            # Context engine tools (lcm_grep, lcm_describe, lcm_expand, etc.)
            spinner = None
            if agent._should_emit_quiet_tool_messages():
                face = random.choice(KawaiiSpinner.get_waiting_faces())
                emoji = _get_tool_emoji(function_name)
                preview = _build_tool_preview(function_name, function_args) or function_name
                spinner = KawaiiSpinner(f"{face} {emoji} {preview}", spinner_type='dots', print_fn=agent._print_fn)
                spinner.start()
            _ce_result = None
            try:
                function_result = agent.context_compressor.handle_tool_call(function_name, function_args, messages=messages)
                _ce_result = function_result
            except Exception as tool_error:
                function_result = json.dumps({"error": f"Context engine tool '{function_name}' failed: {tool_error}"})
                logger.error("context_engine.handle_tool_call raised for %s: %s", function_name, tool_error, exc_info=True)
            finally:
                tool_duration = time.time() - tool_start_time
                cute_msg = _get_cute_tool_message_impl(function_name, function_args, tool_duration, result=_ce_result)
                if spinner:
                    spinner.stop(cute_msg)
                elif agent._should_emit_quiet_tool_messages():
                    agent._vprint(f"  {cute_msg}")
        elif agent._rag_manager and agent._rag_manager.has_tool(function_name):
            spinner = None
            if agent._should_emit_quiet_tool_messages() and agent._should_start_quiet_spinner():
                face = random.choice(KawaiiSpinner.get_waiting_faces())
                emoji = _get_tool_emoji(function_name)
                preview = _build_tool_preview(function_name, function_args) or function_name
                spinner = KawaiiSpinner(f"{face} {emoji} {preview}", spinner_type='dots', print_fn=agent._print_fn)
                spinner.start()
            _rag_result = None
            try:
                function_result = agent._rag_manager.handle_tool_call(function_name, function_args)
                _rag_result = function_result
            except Exception as tool_error:
                function_result = json.dumps({"error": f"RAG tool '{function_name}' failed: {tool_error}"})
                logger.error("rag_manager.handle_tool_call raised for %s: %s", function_name, tool_error, exc_info=True)
            finally:
                tool_duration = time.time() - tool_start_time
                cute_msg = _get_cute_tool_message_impl(function_name, function_args, tool_duration, result=_rag_result)
                if spinner:
                    spinner.stop(cute_msg)
                elif agent._should_emit_quiet_tool_messages():
                    agent._vprint(f"  {cute_msg}")
        elif agent._memory_manager and agent._memory_manager.has_tool(function_name):
            # Memory provider tools (hindsight_retain, honcho_search, etc.)
            # These are not in the tool registry — route through MemoryManager.
            spinner = None
            if agent._should_emit_quiet_tool_messages() and agent._should_start_quiet_spinner():
                face = random.choice(KawaiiSpinner.get_waiting_faces())
                emoji = _get_tool_emoji(function_name)
                preview = _build_tool_preview(function_name, function_args) or function_name
                spinner = KawaiiSpinner(f"{face} {emoji} {preview}", spinner_type='dots', print_fn=agent._print_fn)
                spinner.start()
            _mem_result = None
            try:
                function_result = agent._memory_manager.handle_tool_call(function_name, function_args)
                _mem_result = function_result
            except Exception as tool_error:
                function_result = json.dumps({"error": f"Memory tool '{function_name}' failed: {tool_error}"})
                logger.error("memory_manager.handle_tool_call raised for %s: %s", function_name, tool_error, exc_info=True)
            finally:
                tool_duration = time.time() - tool_start_time
                cute_msg = _get_cute_tool_message_impl(function_name, function_args, tool_duration, result=_mem_result)
                if spinner:
                    spinner.stop(cute_msg)
                elif agent._should_emit_quiet_tool_messages():
                    agent._vprint(f"  {cute_msg}")
        elif agent.quiet_mode:
            spinner = None
            if agent._should_emit_quiet_tool_messages() and agent._should_start_quiet_spinner():
                face = random.choice(KawaiiSpinner.get_waiting_faces())
                emoji = _get_tool_emoji(function_name)
                preview = _build_tool_preview(function_name, function_args) or function_name
                spinner = KawaiiSpinner(f"{face} {emoji} {preview}", spinner_type='dots', print_fn=agent._print_fn)
                spinner.start()
            _spinner_result = None
            try:
                # Executor already recorded the top-level attempt; mark this
                # dispatch managed so model_tools neither duplicates it nor
                # suppresses attempts for direct/nested calls made by the handler.
                with managed_tool_attempt_call():
                    function_result = _ra().handle_function_call(
                        function_name, function_args, effective_task_id,
                        tool_call_id=tool_call.id,
                        session_id=agent.session_id or "",
                        enabled_tools=list(agent.valid_tool_names) if agent.valid_tool_names else None,
                        skip_pre_tool_call_hook=True,
                        enabled_toolsets=getattr(agent, "enabled_toolsets", None),
                        disabled_toolsets=getattr(agent, "disabled_toolsets", None),
                    )
                _spinner_result = function_result
            except Exception as tool_error:
                function_result = f"Error executing tool '{function_name}': {tool_error}"
                logger.error("handle_function_call raised for %s: %s", function_name, tool_error, exc_info=True)
            finally:
                tool_duration = time.time() - tool_start_time
                cute_msg = _get_cute_tool_message_impl(function_name, function_args, tool_duration, result=_spinner_result)
                if spinner:
                    spinner.stop(cute_msg)
                elif agent._should_emit_quiet_tool_messages():
                    agent._vprint(f"  {cute_msg}")
        else:
            try:
                # Executor already recorded the top-level attempt; see quiet-mode
                # branch above for the managed-call contract.
                with managed_tool_attempt_call():
                    function_result = _ra().handle_function_call(
                        function_name, function_args, effective_task_id,
                        tool_call_id=tool_call.id,
                        session_id=agent.session_id or "",
                        enabled_tools=list(agent.valid_tool_names) if agent.valid_tool_names else None,
                        skip_pre_tool_call_hook=True,
                        enabled_toolsets=getattr(agent, "enabled_toolsets", None),
                        disabled_toolsets=getattr(agent, "disabled_toolsets", None),
                    )
            except Exception as tool_error:
                function_result = f"Error executing tool '{function_name}': {tool_error}"
                logger.error("handle_function_call raised for %s: %s", function_name, tool_error, exc_info=True)
            tool_duration = time.time() - tool_start_time

        if isinstance(function_result, str):
            result_preview = function_result if agent.verbose_logging else (
                function_result[:200] if len(function_result) > 200 else function_result
            )
            _result_len = len(function_result)
        else:
            # Multimodal dict result (_multimodal=True) — not sliceable as string
            result_preview = function_result
            _result_len = len(str(function_result))

        # Log tool errors to the persistent error log so [error] tags
        # in the UI always have a corresponding detailed entry on disk.
        _is_error_result, _ = _detect_tool_failure(function_name, function_result)
        if _tool_attempt_id:
            finish_tool_attempt(
                agent,
                _tool_attempt_id,
                outcome="error" if _is_error_result else "success",
                committed=False,
            )
        if not _execution_blocked:
            function_result = agent._append_guardrail_observation(
                function_name,
                function_args,
                function_result,
                failed=_is_error_result,
                tool_call_id=getattr(tool_call, "id", "") or "",
            )
            result_preview = function_result if agent.verbose_logging else (
                function_result[:200] if len(function_result) > 200 else function_result
            )
        if _is_error_result:
            logger.warning("Tool %s returned error (%.2fs): %s", function_name, tool_duration, result_preview)
        else:
            logger.info("tool %s completed (%.2fs, %d chars)", function_name, tool_duration, _result_len)

        # Track file-mutation outcome for the turn-end verifier.  See
        # the concurrent path for the rationale; both paths must feed
        # the same state so the footer reflects every tool call in the
        # turn, not just the parallel ones.
        if not _execution_blocked:
            try:
                agent._record_file_mutation_result(
                    function_name, function_args, function_result, _is_error_result,
                )
            except Exception as _ver_err:
                logging.debug("file-mutation verifier record failed: %s", _ver_err)

            # HP-303d: record verification evidence for terminal commands
            if function_name == "terminal":
                _record_terminal_evidence(agent, function_args, function_result)

        if not _execution_blocked and agent.tool_progress_callback:
            try:
                agent.tool_progress_callback(
                    "tool.completed", function_name, None, None,
                    duration=tool_duration, is_error=_is_error_result,
                    result=function_result,
                )
            except Exception as cb_err:
                logging.debug(f"Tool progress callback error: {cb_err}")

        # Attempt-write failures never started: leave activity/_current_tool
        # untouched (they were never set for this call).
        if not _attempt_write_failed:
            agent._current_tool = None
            agent._touch_activity(f"tool completed: {function_name} ({tool_duration:.1f}s)")

        if agent.verbose_logging:
            logging.debug(f"Tool {function_name} completed in {tool_duration:.2f}s")
            _log_result = _multimodal_text_summary(function_result)
            logging.debug(f"Tool result ({len(_log_result)} chars): {_log_result}")

        if not _execution_blocked and agent.tool_complete_callback:
            try:
                agent.tool_complete_callback(tool_call.id, function_name, function_args, function_result)
            except Exception as cb_err:
                logging.debug(f"Tool complete callback error: {cb_err}")

        function_result = maybe_persist_tool_result(
            content=function_result,
            tool_name=function_name,
            tool_use_id=tool_call.id,
            env=get_active_env(effective_task_id),
        ) if not _is_multimodal_tool_result(function_result) else function_result

        # Discover subdirectory context files from tool arguments
        subdir_hints = agent._subdirectory_hints.check_tool_call(function_name, function_args)
        if subdir_hints:
            if _is_multimodal_tool_result(function_result):
                _append_subdir_hint_to_multimodal(function_result, subdir_hints)
            else:
                function_result += subdir_hints

        # Unwrap _multimodal dicts to an OpenAI-style content list
        # (see parallel path for rationale). String results pass through.
        _tool_content = agent._tool_result_content_for_active_model(function_name, function_result)
        messages.append(make_tool_result_message(function_name, _tool_content, tool_call.id))

        # ── Per-tool /steer drain ───────────────────────────────────
        # Drain pending steer BETWEEN individual tool calls so the
        # injection lands as soon as a tool finishes — not after the
        # entire batch.  The model sees it on the next API iteration.
        agent._apply_pending_steer_to_tool_results(messages, 1)

        if not agent.quiet_mode:
            if agent.verbose_logging:
                safe_print(f"  ✅ Tool {i} completed in {tool_duration:.2f}s")
                safe_print(agent._wrap_verbose("Result: ", function_result))
            else:
                _fr_str = function_result if isinstance(function_result, str) else str(function_result)
                response_preview = _fr_str[:agent.log_prefix_chars] + "..." if len(_fr_str) > agent.log_prefix_chars else _fr_str
                safe_print(f"  ✅ Tool {i} completed in {tool_duration:.2f}s - {response_preview}")

        if agent._interrupt_requested and i < len(assistant_message.tool_calls):
            remaining = len(assistant_message.tool_calls) - i
            agent._vprint(f"{agent.log_prefix}⚡ Interrupt: skipping {remaining} remaining tool call(s)", force=True)
            for skipped_tc in assistant_message.tool_calls[i:]:
                skipped_name = skipped_tc.function.name
                messages.append(make_tool_result_message(
                    skipped_name,
                    f"[Tool execution skipped — {skipped_name} was not started. User sent a new message]",
                    skipped_tc.id,
                ))
            break

        if agent.tool_delay > 0 and i < len(assistant_message.tool_calls):
            time.sleep(agent.tool_delay)

    # ── Per-turn aggregate budget enforcement ─────────────────────────
    num_tools_seq = len(assistant_message.tool_calls)
    if num_tools_seq > 0:
        enforce_turn_budget(messages[-num_tools_seq:], env=get_active_env(effective_task_id))

    # ── /steer injection ──────────────────────────────────────────────
    # See _execute_tool_calls_parallel for the rationale. Same hook,
    # applied to sequential execution as well.
    if num_tools_seq > 0:
        agent._apply_pending_steer_to_tool_results(messages, num_tools_seq)




__all__ = [
    "execute_tool_calls_concurrent",
    "execute_tool_calls_sequential",
]
