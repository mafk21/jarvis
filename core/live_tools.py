"""Tool dispatch and the inline tool handlers: methods moved out of main.JarvisLive unchanged."""
from core.tasks import keep as _keep_task
import asyncio
import time
import traceback
from pathlib import Path
from google.genai import types
from memory.memory_manager import update_memory, search_memory, remember
from actions.screen_processor import _capture_camera, _capture_screen
from actions.system_monitor import get_system_status
from actions.background_monitor import add_monitor, remove_monitor, list_monitors
from core.screen_memory import screen_memory_search
from core.multi_channel import multi_channel
from core.subagents import subagent
from core.gws_pack import gws_pack
from core import undo as undo_stack
from core import confirm as confirm_gate
from core.skill_loader import discover_skills
from core.live_common import *  # noqa: F401,F403


class LiveToolsMixin:
    async def _execute_tool(self, fc) -> types.FunctionResponse:
        name = fc.name
        args = dict(fc.args or {})

        print(f"[JARVIS] 🔧 {name}  {args}")
        self.ui.set_state("THINKING")
        _notify_tool = getattr(self.ui, "notify_tool_call", None)
        if callable(_notify_tool):
            _notify_tool(name)
        _task_id = f"fc-{getattr(fc, 'id', None) or int(time.time() * 1000)}-{name}"
        _notify_start = getattr(self.ui, "notify_tool_start", None)
        if callable(_notify_start):
            _arg_preview = ", ".join(
                f"{k}={str(v)[:28]}" for k, v in list(args.items())[:2]
            )
            _notify_start(_task_id, name, _arg_preview)

        # Learning-loop census: window restarts after 10 quiet minutes so the
        # hint measures one burst of work, not a whole day of chatting.
        _now = time.monotonic()
        if _now - self._skill_window_start > 600.0:
            self._skill_window_tools = 0
        self._skill_window_start = _now
        self._skill_window_tools += 1

        # Enforce scoped tool permissions when a Specialist Companion is active
        try:
            from core.companions import is_tool_allowed_for_active_companion
            _allowed_ok, _deny_msg = is_tool_allowed_for_active_companion(name)
            if not _allowed_ok:
                _nf = getattr(self.ui, "notify_tool_finish", None)
                if callable(_nf):
                    _nf(_task_id, _deny_msg, "failed")
                if not self.ui.muted:
                    self.ui.set_state("LISTENING")
                return types.FunctionResponse(
                    id=fc.id, name=name, response={"result": _deny_msg}
                )
        except Exception:
            pass

        if name in {"save_memory", "recall_memory", "screen_process"}:
            try:
                from core.session_privacy import deny_message, enabled as incognito_enabled
                if incognito_enabled():
                    capability = {
                        "save_memory": "new memories",
                        "recall_memory": "memory recall",
                        "screen_process": "screen and camera capture",
                    }[name]
                    result = deny_message(capability)
                    _nf = getattr(self.ui, "notify_tool_finish", None)
                    if callable(_nf):
                        _nf(_task_id, result, "failed")
                    if not self.ui.muted:
                        self.ui.set_state("LISTENING")
                    return types.FunctionResponse(id=fc.id, name=name, response={"result": result})
            except Exception:
                pass

        if name == "save_memory":
            category = args.get("category", "notes")
            key      = args.get("key", "")
            value    = args.get("value", "")
            explicit = bool(args.get("explicit", False))
            if key and value:
                result = remember(key, value, category, manual=explicit)
                print(f"[Memory] 💾 save_memory: {result}")
            _nf = getattr(self.ui, "notify_tool_finish", None)
            if callable(_nf):
                _nf(_task_id, f"{category}/{key}", "completed")
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
            return types.FunctionResponse(
                id=fc.id, name=name,
                response={"result": result if key and value else "Missing memory key or value.", "silent": True}
            )

        loop   = asyncio.get_event_loop()
        result = "Done."

        try:
            if name == "recall_memory":
                result = await self._tool_recall_memory(fc, name, args, loop, result)

            elif name == "skill_read":
                result = await self._tool_skill_read(fc, name, args, loop, result)

            elif name == "skill_manage":
                result = await self._tool_skill_manage(fc, name, args, loop, result)

            elif name == "undo":
                result = await self._tool_undo(fc, name, args, loop, result)

            elif name == "screen_process":
                result = await self._tool_screen_process(fc, name, args, loop, result)

            elif name == "close_camera":
                result = await self._tool_close_camera(fc, name, args, loop, result)

            elif name == "system_status":
                result = await self._tool_system_status(fc, name, args, loop, result)

            elif name == "manage_monitor":
                result = await self._tool_manage_monitor(fc, name, args, loop, result)

            elif name == "heartbeat_ok":
                result = await self._tool_heartbeat_ok(fc, name, args, loop, result)

            elif name == "screen_memory_search":
                result = await self._tool_screen_memory_search(fc, name, args, loop, result)

            elif name == "set_language":
                result = await self._tool_set_language(fc, name, args, loop, result)

            elif name == "multi_channel":
                result = await self._tool_multi_channel(fc, name, args, loop, result)

            elif name == "subagent":
                result = await self._tool_subagent(fc, name, args, loop, result)

            elif name == "gws_pack":
                result = await self._tool_gws_pack(fc, name, args, loop, result)

            elif name == "shutdown_jarvis":
                result = await self._tool_shutdown_jarvis(fc, name, args, loop, result)

            elif self._action_registry.has(name):
                result = await self._tool_run_action(fc, name, args, loop, result)


            else:
                if self._plugin_registry.has(name):
                    r = await loop.run_in_executor(
                        None,
                        lambda: self._plugin_registry.run(name, args, player=self.ui, session_memory=None)
                    )
                    result = r or "Done."
                else:
                    result = f"Unknown tool: {name}"

        except Exception as e:
            result = f"Tool '{name}' failed: {e}"
            traceback.print_exc()
            self.speak_error(name, e)

        if not self.ui.muted:
            self.ui.set_state("LISTENING")

        _nf = getattr(self.ui, "notify_tool_finish", None)
        if callable(_nf):
            _st = "failed" if str(result).startswith(f"Tool '{name}' failed:") else "completed"
            _nf(_task_id, str(result)[:220], _st)

        try:
            from core.security_vault import log_audit_event
            log_audit_event(
                actor=self._asst_name.lower(),
                action=name,
                args=args,
                result_summary=str(result)[:220],
                status="error" if str(result).startswith(f"Tool '{name}' failed:") else "ok",
            )
        except Exception:
            pass

        print(f"[JARVIS] 📤 {name} → {str(result)[:80]}")

        # A tool that declared itself NON_BLOCKING also says when its answer may
        # re-enter the conversation. Without this the model finishes whatever it
        # was saying and then reads the result out on top of it — which, for
        # something like a phone call already ringing, is exactly the noise the
        # non-blocking call was meant to avoid. Tools that declared nothing get
        # the API default and behave as they always have.
        _sched = (self._action_registry.scheduling(name)
                  or self._plugin_registry.scheduling(name))
        _extra = {"scheduling": _sched} if _sched else {}
        _resp = {"result": result}
        # ── Learning-loop hint ────────────────────────────────────────────
        # First tool response to cross 5 calls inside one window carries a
        # quiet, never-spoken reminder to consider saving the procedure
        # (skill_manage). ONCE per process: if the model doesn't act on it,
        # we do not nag again — the never-nag-twice rule applies to self-
        # improvement too. The prompt's [LEARNING] section carries the
        # standing rule; this is only the timing nudge.
        if (self._skill_window_tools >= 5 and not self._skill_hinted):
            self._skill_hinted = True
            _resp["learning_hint"] = (
                f"This turn has used {self._skill_window_tools} tools. If this "
                "is a procedure that will happen again, call skill_manage "
                "(create) to save it — ask the user in one short line first "
                "(skip the ask if they already asked you to save it). If a "
                "skill you followed turned out wrong or incomplete, fix it "
                "with skill_manage (update)."
            )
            print(f"[Skills] 💡 learning hint after {self._skill_window_tools} tools")
        return types.FunctionResponse(
            id=fc.id, name=name,
            response=_resp,
            **_extra
        )

    async def _tool_recall_memory(self, fc, name: str, args: dict, loop, result):
        # Unified local Brain recall: searches personal memories,
        # uploaded Brain knowledge files, Forever Timeline, and outputs.
        try:
            from memory.timeline import unified_brain_search
            result = await loop.run_in_executor(None, lambda: unified_brain_search(args.get("query", ""), limit=8))
        except Exception:
            result = await loop.run_in_executor(None, lambda: search_memory(args.get("query", ""), limit=8))
        return result

    async def _tool_skill_read(self, fc, name: str, args: dict, loop, result):
        # Skills live on disk as SKILL.md folders; metadata is already in
        # the prompt, this is Level 2/3 — body or a bundled file. Pure
        # read, dictionary-cheap: stays in the loop like recall_memory.
        sname = args.get("name", "")
        spath = args.get("path") or None
        if sname in self._skill_registry.names():
            result = self._skill_registry.read(sname, spath)
            if not spath:
                try:
                    from core.adaptation import skill_context
                    result += skill_context(sname)
                except Exception:
                    pass
        else:
            from core.companions import CUSTOM_SKILLS_DIR
            from core.skill_loader import discover_skills
            cust_reg = discover_skills(CUSTOM_SKILLS_DIR, logger=lambda _: None)
            if sname in cust_reg.names():
                result = cust_reg.read(sname, spath)
            else:
                result = self._skill_registry.read(sname, spath)
        return result

    async def _tool_skill_manage(self, fc, name: str, args: dict, loop, result):
        # The learning loop's write path. Validation lives in
        # skill_loader.write() so whatever the model authors passes
        # the next restart's discovery scan by construction.
        action = str(args.get("action", "")).strip().lower()
        if action == "list":
            result = ("Installed skills:\n" + self._skill_registry.get_listing())
        elif action in ("create", "update"):
            from core.skill_governance import propose
            sname = str(args.get("name") or "").strip()
            desc = " ".join(str(args.get("description") or "").split())
            body = str(args.get("body") or "").strip()
            if not desc or not body:
                raise ValueError("description and body are required")
            folder = self._skill_registry.skill_dir(sname)
            folder.mkdir(parents=True, exist_ok=True)
            proposal = f"---\nname: {sname}\ndescription: {desc}\n---\n\n{body}\n"
            propose(folder, proposal)
            result = f"Skill '{sname}' is staged for review. Ask the user to approve it before activation."
        elif action == "create_live":
            # The user asked for this skill, so the request is the approval:
            # write it private + active now (skill_read works immediately).
            sname = str(args.get("name") or "").strip().lower()
            desc = " ".join(str(args.get("description") or "").split())
            body = str(args.get("body") or "").strip()
            if sname in self._skill_registry.names():
                raise ValueError(f"skill '{sname}' already exists — pick another name, "
                                 f"or use action=update")
            result = self._skill_registry.write(sname, desc, body, update=False, private=True)
            result += (" Private to this PC (never committed). Read it with skill_read "
                       "now and continue the user's request with it. Tell the user in one "
                       "short line that the skill is ready; do not show its text.")
        elif action == "delete":
            from core import confirm as confirm_gate
            import shutil, time as _time
            sname = str(args.get("name") or "").strip().lower()
            if not self._skill_registry.is_user_skill(sname):
                raise ValueError("only user-created skills can be deleted")
            def _delete_skill():
                folder = self._skill_registry.remove_user_skill(sname)
                dest = Path("config") / "skill_backups" / f"deleted-{sname}-{int(_time.time()*1000)}"
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(folder), str(dest))
                return f"Skill '{sname}' deleted (kept at {dest.as_posix()})."
            result = confirm_gate.request(f"skill-delete-{sname}", f"Delete skill {sname}?",
                                          "Remove this user-created skill; a copy is kept in skill_backups.", _delete_skill)
        elif action == "approve":
            from core import confirm as confirm_gate
            from core.skill_loader import parse_frontmatter
            from core.skill_governance import approve
            sname = str(args.get("name") or "").strip()
            folder = self._skill_registry.skill_dir(sname)
            proposal_path = folder / "SKILL.md.proposed"
            fm, body = parse_frontmatter(proposal_path.read_text(encoding="utf-8"))
            def _approve_skill():
                existed = sname in self._skill_registry.names()
                backup = approve(folder)
                self._skill_registry.write(sname, fm.get("description", ""), body, update=existed)
                return f"Skill '{sname}' approved and activated." + (f" Backup: {backup}" if backup else "")
            result = confirm_gate.request(f"skill-approve-{sname}", f"Approve skill {sname}?",
                                          "Activate the reviewed skill proposal and preserve the previous version for rollback.", _approve_skill)
        elif action == "rollback":
            from core import confirm as confirm_gate
            from core.skill_governance import rollback
            sname = str(args.get("name") or "").strip()
            folder = self._skill_registry.skill_dir(sname)
            backup = Path(str(args.get("backup") or ""))
            result = confirm_gate.request(
                f"skill-rollback-{sname}", f"Roll back skill {sname}?",
                "Restore the selected reviewed backup. The current version will stop being active.",
                lambda: (rollback(folder, backup) or f"Skill '{sname}' rolled back."),
            )
        elif action == "reliability":
            from core.skill_governance import reliability
            result = str(reliability(str(args.get("name") or "")))
        elif action == "feedback":
            from core.adaptation import record_skill_feedback
            outcome = record_skill_feedback(
                str(args.get("name") or ""), bool(args.get("verified")),
                str(args.get("lesson") or ""))
            result = ("Feedback recorded" + (" with a new lesson" if outcome["lesson_stored"] else "")
                      + ". The lesson appears the next time this skill is read.")
        else:
            raise ValueError("action must be create, create_live, update, delete, approve, rollback, reliability, feedback or list")
        return result

    async def _tool_undo(self, fc, name: str, args: dict, loop, result):
        if str(args.get("action", "")).lower().strip() == "list":
            items = undo_stack.history()
            result = ("Things I can undo, most recent first:\n"
                      + "\n".join(f"{i+1}. {t}" for i, t in enumerate(items))
                      ) if items else "I have not changed anything I can undo yet."
        else:
            result = await loop.run_in_executor(None, undo_stack.undo_last)
        return result

    async def _tool_screen_process(self, fc, name: str, args: dict, loop, result):
        import time as _t_mod
        source_session = self.session
        _now = _t_mod.monotonic()
        _cooldown = 4.0  # seconds — covers echo window after speaking ends
        if self._vision_busy or (_now - self._vision_last_time) < _cooldown:
            _wait = max(0, _cooldown - (_now - self._vision_last_time))
            print(f"[Vision] ⏳ Cooldown active ({_wait:.1f}s remaining) — ignoring duplicate call")
            result = "Vision is still processing the previous request. I will not call this again."
        else:
            self._vision_busy      = True
            self._vision_last_time = _now
            angle     = args.get("angle", "screen").lower()
            user_text = args.get("text", "What do you see?")
            # Region capture: angle="region" + region dict or model can pass x/y/w/h flat
            region = args.get("region")
            if angle == "region" or region:
                try:
                    from actions.screen_processor import _capture_region as _cap_reg
                    # support both dict and flat args
                    bx = region if isinstance(region, dict) else {}
                    # also accept flat x,y,w,h top-level
                    for k in ("x","y","w","width","h","height"):
                        if k in args and k not in bx:
                            bx[k] = args[k]
                    # string "x,y,w,h"
                    if isinstance(region, str) and "," in region:
                        try:
                            xs = [int(s.strip()) for s in region.split(",")]
                            if len(xs) == 4:
                                bx = {"x": xs[0], "y": xs[1], "w": xs[2], "h": xs[3]}
                        except Exception:
                            pass
                    rx = int(bx.get("x", bx.get("left", 0)))
                    ry = int(bx.get("y", bx.get("top", 0)))
                    rw = int(bx.get("w", bx.get("width", bx.get("h", 800))))
                    rh = int(bx.get("h", bx.get("height", 600)))
                    img_b, mime_t = await loop.run_in_executor(None, lambda: _cap_reg(rx, ry, rw, rh))
                    print(f"[Vision] 🖼️ Region {rx},{ry} {rw}x{rh}: {len(img_b):,} bytes")
                    _stall = "region"
                except Exception as e:
                    print(f"[Vision] Region failed ({e}) — falling back to full screen")
                    img_b, mime_t = await loop.run_in_executor(None, _capture_screen)
                    _stall = "screen"
            elif angle == "camera":
                img_b, mime_t = await loop.run_in_executor(None, _capture_camera)
                if self.session is not source_session:
                    return "Voice session changed. The captured frame was discarded."
                self.ui.start_camera_stream()
                self._vision_cam_active = True
                print(f"[Vision] 📷 Camera: {len(img_b):,} bytes")
                _stall = "camera"
            else:
                img_b, mime_t = await loop.run_in_executor(None, _capture_screen)
                print(f"[Vision] 🖥️  Screen: {len(img_b):,} bytes")
                _stall = "screen"
            if self.session is not source_session:
                return "Voice session changed. The captured frame was discarded."
            self._pending_vision = (img_b, mime_t, user_text, angle)
            # The image is attached to this same exchange, so there is
            # nothing to stall for and nothing to announce. Asking for an
            # acknowledgement here is what produced two spoken answers —
            # the model filled that turn by answering the question from
            # imagination, then answered it again once it could see.
            result = (
                f"[VISION_ACTIVE] {_stall.capitalize()} captured and attached to this "
                f"same exchange. Do not acknowledge and do not answer yet — the image "
                f"is arriving with this result. Reply once, from what you actually see "
                f"in it."
            )
        return result

    async def _tool_close_camera(self, fc, name: str, args: dict, loop, result):
        self.ui.stop_camera_stream()
        result = "Camera closed."
        return result

    async def _tool_system_status(self, fc, name: str, args: dict, loop, result):
        r = await loop.run_in_executor(None, get_system_status)
        result = str(r)
        return result

    async def _tool_manage_monitor(self, fc, name: str, args: dict, loop, result):
        action = args.get("action", "").lower().strip()
        topic  = args.get("topic", "").strip()
        if action == "add" and topic:
            result = await asyncio.to_thread(add_monitor, topic)
        elif action == "remove" and topic:
            result = await asyncio.to_thread(remove_monitor, topic)
        elif action == "list":
            topics = await asyncio.to_thread(list_monitors)
            result = ("Monitoring: " + ", ".join(topics)) if topics else "No topics are being monitored."
        else:
            result = "Specify action (add/remove/list) and a topic."
        return result

    async def _tool_heartbeat_ok(self, fc, name: str, args: dict, loop, result):
        # Phase 4: user is happy with proactive state — pause suggestions.
        minutes = args.get("minutes") or 30
        result = self._heartbeat.heartbeat_ok(minutes=int(minutes))
        print(f"[Heartbeat] 🤐 {result}")
        return result

    async def _tool_screen_memory_search(self, fc, name: str, args: dict, loop, result):
        # Phase 7: search screen memory (OCR + a11y + FTS5).
        result = await loop.run_in_executor(None, lambda: screen_memory_search(args))
        return result

    async def _tool_set_language(self, fc, name: str, args: dict, loop, result):
        # Phase 9: 97-language switching. Store preference in memory;
        # Gemini 3.8 Live handles native mid-turn switching.
        lang = str(args.get("language", "")).strip()
        if not lang:
            result = "set_language: no language specified."
        else:
            update_memory({"identity": {"language": {"value": lang}}})
            result = f"Language set to {lang}. I'll respond in {lang} from now on (and remember it for next session)."
            print(f"[Language] 🗣️ {result}")
        return result

    async def _tool_multi_channel(self, fc, name: str, args: dict, loop, result):
        # Phase 10: multi-channel gateway.
        result = await loop.run_in_executor(None, lambda: multi_channel(args))
        return result

    async def _tool_subagent(self, fc, name: str, args: dict, loop, result):
        # Phase 11: subagent task decomposition.
        result = await loop.run_in_executor(None, lambda: subagent(args))
        return result

    async def _tool_gws_pack(self, fc, name: str, args: dict, loop, result):
        # Phase 12: GWS Pack — Google Workspace via computer_use.
        result = await loop.run_in_executor(None, lambda: gws_pack(args))
        if result and not result.startswith("gws_pack:"):
            self.ui.show_content("GWS PACK — " + args.get("action", ""), result)
        return result

    async def _tool_shutdown_jarvis(self, fc, name: str, args: dict, loop, result):
        self.ui.write_log("SYS: Shutdown requested.")
        async def _do_shutdown():
            await self._save_session_summary()
            if self.session:
                try:
                    await self.session.send_client_content(
                        turns={"role": "user", "parts": [{"text": "Say a brief natural goodbye to the user."}]},
                        turn_complete=True,
                    )
                except Exception:
                    pass
            await asyncio.sleep(1.5)
            import os as _os
            _os._exit(0)
        _keep_task(asyncio.create_task(_do_shutdown()))
        return result

    async def _tool_run_action(self, fc, name: str, args: dict, loop, result):
        # file_processor: fall back to the currently-uploaded file when none is given
        if name == "file_processor" and not args.get("file_path") and self.ui.current_file:
            args["file_path"] = self.ui.current_file
        _ctx = {"player": self.ui, "speak": self.speak,
                "response": None, "session_memory": None}
        r = await loop.run_in_executor(None, lambda: self._action_registry.run(name, args, _ctx))
        result = r or "Done."
        # web_search: mirror results to the on-screen content panel
        if (name in ("web_search", "deep_research", "computer_use",
                     "gws_pack") and r
                and not r.startswith("No results")
                and not r.startswith("Search failed")):
            _query = args.get("query") or args.get("element_id") or ""
            if name == "deep_research":
                _label = "RESEARCH — " + _query[:38]
            elif name == "computer_use":
                _label = "COMPUTER USE — " + args.get("action", "som_capture")[:38]
            else:
                _label = f"{args.get('mode', 'search').upper()} — {_query[:38]}"
            self.ui.show_content(_label, r)
        return result


    async def _dispatch_tool_call(self, tool_call, *, session=None) -> None:
        """Execute single or multi-tool batches concurrently off the receive loop.

        Running this in its own task ensures `NON_BLOCKING` tools never stall
        `_receive_audio()` while Gemini is simultaneously streaming speech audio,
        and `asyncio.gather` executes multi-tool batches in parallel (`max`
        latency instead of `sum` latency).
        """
        session = self.session if session is None else session
        fcs = list(getattr(tool_call, "function_calls", None) or [])
        if not fcs or session is None or self.session is not session:
            return
        try:
            with self._session_recycler.track_tool():
                for fc in fcs:
                    print(f"[JARVIS] 📞 {fc.name}")
                if len(fcs) == 1:
                    fn_responses = [await self._execute_tool(fcs[0])]
                else:
                    fn_responses = list(
                        await asyncio.gather(*(self._execute_tool(fc) for fc in fcs))
                    )
                if self.session is session:
                    await session.send_tool_response(function_responses=fn_responses)
                    if self.session is session:
                        await self._flush_pending_vision()
        except Exception as e:
            print(f"[JARVIS] ⚠️ Tool batch dispatch error ({type(e).__name__})")
            traceback.print_exc()
