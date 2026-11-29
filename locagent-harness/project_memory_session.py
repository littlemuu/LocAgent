"""Project memory at the session boundary. All review and replay are local."""
from dataclasses import asdict
from pathlib import Path
import sys
from uuid import uuid4

from project_memory import Store, normalize_fact
from project_memory_extract import extract_candidates
from session_store import SessionInterrupted, path_for, records, writer


def session_store(path, config):
    roots = [Path(config["source"])] if config.get("source") else []
    return Store(path.parent, config["task"]["repo"], config["project_memory"], forbidden_roots=roots)


def report_load(row, interaction):
    state = "关闭" if row["off"] else "已加载" if row["entries"] else "未加载"
    truncation = " · 超出上限，已截断" if row["truncated"] else ""
    method = "" if row["tokenizer"] == "unused" else f"（{row['tokenizer']}）"
    filtered = sum(row["filtered"].values())
    excluded = f" · 来源或时间过滤 {filtered} 条" if filtered else ""
    message = f"项目记忆 · {state} · {len(row['entries'])} 条 · {row['tokens']} token{method}{excluded}{truncation}"
    if interaction:
        interaction.line(message, "cyan")
    else:
        print(message, flush=True)


def load_at_start(store, config, log, saved, interaction):
    # Snapshot the actual admitted section before the first provider dispatch.
    # A resume without a checkpoint must send exactly the original system prompt.
    if saved is None:
        loaded = store.load(config["task"], max_tokens=config["project_memory_tokens"], evaluation=True)
        saved = dict(event="project_memory_load", repo=config["task"]["repo"], off=store.path is None,
                     entries=[asdict(e) for e in loaded.entries], text=loaded.text, tokens=loaded.tokens,
                     tokenizer=loaded.tokenizer, truncated=loaded.truncated, filtered=loaded.filtered)
        log.append(saved)
    report_load(saved, interaction)
    return saved["text"]


def reviewed_text(ui, category, original, auto, secrets):
    text = normalize_fact(category, original, secrets=secrets)
    while True:
        ui.line(f"[{category}] {text}")
        choice = ui.choice("y 写入 / n 跳过 / e 编辑条目", auto=auto)
        if choice == "n":
            return None
        if choice == "y":
            return text
        try:
            text = normalize_fact(category, ui.read("输入新的条目正文"), secrets=secrets)
        except ValueError:
            ui.line("条目未通过类别或内容校验。")


def review_candidates(candidates, config, store, log, ui, *, auto=False, reviewed=(), pending=None):
    for candidate in candidates:
        key = (candidate.category, candidate.text)
        if key in reviewed:
            continue
        if pending and key in pending:
            text = normalize_fact(candidate.category, pending[key], secrets=log.secrets)
        else:
            text = reviewed_text(ui, *key, auto, log.secrets)
            if text is not None:
                # Persist authorization before publishing the shared file. Resume
                # can complete a confirmed write after a process or disk failure.
                log.append(dict(event="project_memory_approval", category=candidate.category,
                                candidate=candidate.text, text=text, source_session=config["session_id"]))
        entry = None
        decision = "rejected"
        if text is not None:
            # A newly supplied observation cannot inherit the date of the source task.
            task = config["task"] if text == normalize_fact(*key) else None
            entry = store.add(candidate.category, text, session_id=config["session_id"],
                              task=task, secrets=log.secrets)
            decision = "written" if entry else "duplicate"
            if entry is None and pending and key in pending:
                # The process may have died between atomic rename and receipt.
                entry = next((item for item in store.entries() if
                              (item.category, item.text, item.session_id, item.instance_id, item.base_commit) ==
                              (candidate.category, text, config["session_id"],
                               (task or {}).get("instance_id"), (task or {}).get("base_commit"))), None)
                if entry:
                    decision = "recovered"
        log.append(dict(event="project_memory_write", source_session=config["session_id"],
                        category=candidate.category, candidate=candidate.text, steps=list(candidate.steps),
                        decision=decision, entry=asdict(entry) if entry else None))


def finish_review(path, config, store, log, interaction, *, auto_approve, auto_write):
    if store.path is None:
        return
    reviewed, pending = set(), {}
    candidates_logged = False
    for row in records(path):
        if row["event"] == "project_memory_done":
            return
        if row["event"] == "project_memory_candidates":
            candidates_logged = True
        if row["event"] == "project_memory_approval":
            pending[row["category"], row["candidate"]] = row["text"]
        if row["event"] == "project_memory_write":
            reviewed.add((row["category"], row["candidate"]))
    candidates = extract_candidates(records(path))
    if not candidates_logged:
        log.append(dict(event="project_memory_candidates", candidates=[asdict(c) for c in candidates]))
    if auto_approve and not auto_write:
        reason = "auto_approve_without_memory_auto_write"
    elif not auto_approve and interaction is None and not sys.stdin.isatty():
        reason = "no_reviewer"
    else:
        reason = "reviewed"
    if reason != "reviewed":
        candidates = [c for c in candidates if (c.category, c.text) in pending]
    if candidates:
        from terminal_ui import ReviewPrompt
        try:
            review_candidates(candidates, config, store, log, interaction or ReviewPrompt(),
                              auto=auto_approve and auto_write, reviewed=reviewed, pending=pending)
        except KeyboardInterrupt:
            log.append(dict(event="project_memory_review_interrupted"))
            raise SessionInterrupted from None
    log.append(dict(event="project_memory_done", reason=reason))


def memory_commands(commands):
    memory = commands.add_parser("memory", help="Inspect or maintain reviewed repository facts offline")
    actions = memory.add_subparsers(dest="action", required=True)
    for action in ("show", "edit", "clear"):
        parser = actions.add_parser(action)
        parser.add_argument("--repo", required=True, help="Repository name, e.g. dask/dask")
        parser.add_argument("--project-memory", default="auto", metavar="auto|PATH")
        if action == "edit":
            parser.add_argument("--from-session", metavar="ID",
                                help="Review candidates from a completed journal; retain source provenance")


def manage_memory(args):
    from terminal_ui import ReviewPrompt
    store = Store(args.runs_dir, args.repo, args.project_memory)
    if store.path is None:
        raise ValueError("Choose auto or a project memory file to manage")
    ui = ReviewPrompt()
    if args.action == "show":
        display_entries(store, ui)
        return
    import_id = getattr(args, "from_session", None)
    if import_id:
        source = path_for(args.runs_dir, import_id)
        if source.is_symlink() or not source.is_file():
            raise ValueError("Expected a regular session journal")
        rows = records(source)
        try:
            config = next(rows, {})
            if (config.get("event") != "session" or config.get("session_id") != import_id
                    or config.get("task", {}).get("repo") != args.repo
                    or not any(row["event"] == "result" for row in rows)):
                raise ValueError("Expected a completed session for this repository")
        finally:
            rows.close()
    sid = "memory-" + uuid4().hex
    audit = path_for(args.runs_dir, sid)
    with writer(audit, new=True) as log:
        log.append(dict(event="session", mode="project-memory-management", session_id=sid, repo=args.repo))
        if import_id:
            review_candidates(extract_candidates(records(source)), config, store, log, ui)
        elif args.action == "clear":
            log.append(dict(event="project_memory_clear_requested", repo=args.repo))
            cleared = store.clear()
            log.append(dict(event="project_memory_clear", repo=args.repo, count=cleared))
        else:
            entries = display_entries(store, ui)
            choice = ui.read("输入要编辑的序号，+ 新增，回车退出").strip()
            if not choice:
                log.append(dict(event="result", status="cancelled"))
                return
            old = None
            if choice == "+":
                category = ui.read("类别 env / test / layout / tool / pitfall").strip()
            elif choice.isascii() and choice.isdigit() and 1 <= int(choice) <= len(entries):
                old = entries[int(choice) - 1]
                category = old.category
            else:
                raise ValueError("Invalid entry number")
            text = normalize_fact(category, ui.read("输入新的条目正文"))
            approved = reviewed_text(ui, category, text, False, ())
            if approved is not None:
                log.append(dict(event="project_memory_approval", category=category, text=approved,
                                previous=asdict(old) if old else None, source_session=sid))
                if old:
                    entry = store.replace(old, category, approved, session_id=sid, task=None)
                else:
                    entry = store.add(category, approved, session_id=sid, task=None)
                log.append(dict(event="project_memory_write", decision="written" if entry else "duplicate",
                                entry=asdict(entry) if entry else None))
        log.append(dict(event="result", status="completed"))
    ui.line(f"记忆操作日志 · {sid}")


def display_entries(store, ui):
    entries = store.entries()
    for number, entry in enumerate(entries, 1):
        ui.line(f"{number}. [{entry.category}] {entry.text} · {entry.session_id} · {entry.written_at}")
    if not entries:
        ui.line("项目记忆为空。")
    return entries
