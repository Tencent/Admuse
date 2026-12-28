"""Translate captured browser observations into scoped findings, not delivery approval."""

import re
from urllib.parse import parse_qs, urlsplit


MODEL_SCORES = ("guide", "mechanic", "pacing", "layout", "copy", "endcard")
CTA_KINDS = {"cta", "host_message", "store_navigation"}


def target(url):
    """Canonical observed identity; do not retain credentials/query strings."""
    try:
        u = urlsplit(url or "")
        host = u.hostname or ""
        default_origin = not (u.username or u.password) and u.port in {None, 443}
        if host in {"apps.apple.com", "itunes.apple.com"} and (
            u.scheme == "https" and default_origin or u.scheme == "itms-apps" and default_origin and u.port is None
        ):
            match = re.search(r"/id([0-9]+)(?:/|$)", u.path)
            if match:
                return "https://apps.apple.com/app/id" + match[1]
        if (host == "play.google.com" and u.scheme == "https" and default_origin and u.path == "/store/apps/details"
                or u.scheme == "market" and u.netloc == "details"):
            app = parse_qs(u.query).get("id", [""])[0]
            if re.fullmatch(r"[a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)+", app):
                return "https://play.google.com/store/apps/details?id=" + app
        if u.scheme in {"http", "https"} and host and not (u.username or u.password):
            port = u.port
            return f"{u.scheme}://{host}{f':{port}' if port else ''}"
    except (ValueError, TypeError):
        pass
    return None


def is_store(identity):
    return bool(identity and identity.startswith((
        "https://apps.apple.com/app/id", "https://play.google.com/store/apps/details?id="
    )))


def short_store(identity):
    if "apps.apple.com" in identity:
        return "App Store · " + identity.rsplit("/", 1)[-1]
    return "Google Play · " + identity.rsplit("=", 1)[-1]


def checks_for(obs, expected, forbid_early):
    checks = {}

    def put(key, status, reason, *, warning=False, **extra):
        checks[key] = {"status": status, "reason": reason, "warning": warning, **extra}

    def row_refs(rows):
        return [r["source_ms"] for r in rows[:8]]

    events = obs["events"]
    actions = obs["actions"]
    first = actions[0]["source_ms"] if actions else None
    all_cta = [e for e in events if e["kind"] in CTA_KINDS]
    cta = [e for e in all_cta if e.get("action_id") and e.get("trusted_input")]
    unintended = [e for e in all_cta
                  if first is None or e["source_ms"] < first or e.get("action_id") == "a1"]
    representative = cta[0] if cta else (all_cta[0] if all_cta else None)
    if representative:
        # A wrapper and the actual browser navigation may report the same outcome.
        # Do not silently drop distinct observed store IDs.
        distinct = {e["target"] for e in cta if is_store(e.get("target"))}
        requested = {e["target"] for e in all_cta if is_store(e.get("target"))}
        observed = next(iter(distinct)) if len(distinct) == 1 else None
        requested_target = next(iter(requested)) if len(requested) == 1 else None
    else:
        distinct, requested, observed, requested_target = set(), set(), None, None

    if obs["boot_ms"] is not None:
        put("boot", "passed", "scene_visible", warning=obs["boot_ms"] > 3000,
            source_ms=obs["boot_ms"])
    else:
        put("boot", "needs_human", "scene_not_confirmed_within_window")
    confirmed = [a for a in actions if a.get("feedback") == "visible_change"]
    if confirmed:
        put("response", "passed", "visible_change_after_input_against_idle", source_ms=confirmed[0]["source_ms"],
            scope="visual_feedback_candidate_not_gameplay_progress")
    else:
        shortened = any(a.get("feedback_window_insufficient") for a in actions)
        put("response", "needs_human", "feedback_window_insufficient" if shortened
            else "no_unambiguous_feedback_on_attempted_path")
    blocked = [e for e in events if e["kind"] == "external_resource"]
    missing = [e for e in events if e["kind"] == "local_resource_missing"]
    complete = bool(obs["boot_ms"] is not None and confirmed)
    if missing:
        put("assets", "needs_human", "packaged_resource_unavailable_importance_unknown", source_times_ms=row_refs(missing))
    elif blocked:
        put("assets", "needs_human", "external_dependency_blocked", source_times_ms=row_refs(blocked))
    else:
        put("assets", "passed" if complete else "needs_human", "no_missing_on_observed_path" if complete else "path_incomplete")
    if blocked:
        put("offline", "needs_human", "external_request_blocked_dependency_unknown", source_times_ms=row_refs(blocked))
    else:
        put("offline", "passed" if complete else "needs_human",
            "no_external_resource_observed" if complete else "path_incomplete")
    errors = [e for e in events if e["kind"] in {"page_error", "console_error", "page_crash"}]
    if any(e["kind"] == "page_crash" for e in errors):
        put("stable", "failed", "renderer_crashed", source_times_ms=row_refs(errors))
    elif complete:
        put("stable", "passed", "observed_path_rendered", warning=bool(errors), source_times_ms=row_refs(errors))
    else:
        put("stable", "needs_human", "path_incomplete", source_times_ms=row_refs(errors))
    heard = [e for e in events if e["kind"] == "audio_output" and e.get("audible") is True]
    audio = [e for e in events if e["kind"] == "audio_attempt"]
    if heard:
        put("mute", "passed", "page_audio_in_recording", source_ms=heard[0]["source_ms"],
            scope="audio_capture_only_not_mute_or_background_music")
    elif audio:
        put("mute", "not_performed", "audio_attempt_not_in_recording", source_times_ms=row_refs(audio))
    else:
        put("mute", "not_performed", "audible_output_not_measured")
    # A store request we produced by tapping an end card does not satisfy the page's own rule.
    page_store = [e for e in all_cta if not e.get("endcard_marker")]
    rules = [e for e in events if e.get("kind") == "end_rule" and isinstance(e.get("reason"), str)]
    known_rules = {"time", "fails", "fail", "win", "successes", "success"}
    ruled = rules[-1] if rules and rules[-1].get("reason") in known_rules else None
    auto_store = next((e for e in page_store if ruled and e["source_ms"] >= ruled["source_ms"] - 80), None)
    late_store = next((e for e in page_store if e["source_ms"] >= 8000 and any(
        a.get("feedback") == "visible_change" and a["source_ms"] <= e["source_ms"] for a in actions)), None)
    if forbid_early and unintended:
        put("cta", "failed", "prohibited_early_cta", source_ms=unintended[0]["source_ms"])
    elif cta:
        put("cta", "passed", "trusted_input_called_cta", warning=bool(unintended),
            source_ms=representative["source_ms"], scope=representative["scope"])
    elif auto_store:
        # Success, failure, and the timer open the store after the finger has lifted.
        put("cta", "passed", "page_end_rule_requested_store",
            source_ms=auto_store["source_ms"], scope=auto_store.get("scope"))
        representative = auto_store
    elif late_store:
        # A store request during play is the redirect, even when it is not inside the finger call.
        put("cta", "passed", "observed_store_request",
            source_ms=late_store["source_ms"], scope=late_store.get("scope"))
        representative = late_store
    else:
        put("cta", "needs_human", "request_seen_but_input_unconfirmed" if all_cta else "cta_not_observed",
            source_ms=representative["source_ms"] if representative else None)
    watched = any(e.get("kind") == "end_rule_watched" for e in events)
    played = (obs.get("elapsed_ms") or 0) - first if first is not None else 0
    if page_store:
        named = rules[-1]["reason"] if rules else ""
        put("end_rule", "passed", "auto_redirect_" + named if named in known_rules else "auto_redirect_store_request",
            source_ms=page_store[0]["source_ms"])
    elif rules:
        put("end_rule", "failed", "end_rule_without_store_request", source_ms=rules[-1]["source_ms"])
    elif watched and sum(1 for a in actions if a.get("feedback") == "visible_change") < 3:
        # An idle end card is not the page's success, failure, or 30-second rule.
        put("end_rule", "needs_human", "idle_end_before_play", source_ms=first)
    elif played >= 32000 and sum(1 for a in actions if a.get("feedback") == "visible_change") >= 4:
        put("end_rule", "failed", "auto_redirect_missing", source_ms=first)
    elif watched or played >= 32000:
        put("end_rule", "needs_human", "play_not_engaged", source_ms=first)
    else:
        put("end_rule", "not_performed", "auto_redirect_not_reached")
    if not expected:
        put("destination", "not_performed", "no_expected_store_id", observed=observed, requested=sorted(requested))
    elif len(distinct) > 1 or (not observed and len(requested) > 1):
        put("destination", "needs_human", "multiple_store_targets_observed", expected=expected, observed=None)
    elif observed:
        put("destination", "passed" if observed == expected else "failed",
            "store_parameter_matches" if observed == expected else "store_parameter_mismatch",
            expected=expected, observed=observed)
    elif requested_target == expected:
        # This check is about the parameter, not about what caused the request.
        put("destination", "passed", "observed_request_parameter_matches_trigger_unconfirmed",
            expected=expected, observed=requested_target, trigger_verified=False)
    elif requested_target:
        put("destination", "needs_human", "unattributed_request_parameter_differs",
            expected=expected, observed=requested_target, trigger_verified=False)
    else:
        put("destination", "needs_human", "store_parameter_unverified", expected=expected, observed=None,
            requested=sorted(requested))

    path_incomplete = obs.get("play_path") in {"script_incomplete", "page_path_incomplete"}
    reached = checks.get("cta", {}).get("status") == "passed" and checks.get("end_rule", {}).get("status") == "passed"
    if reached and obs.get("play_path") == "page_path_incomplete":
        # The page already requested the store. Running out of gestures is not a defect.
        path_incomplete = False
    if path_incomplete:
        unconfirmed = [e for e in events if e["kind"] in {"script_step_unconfirmed", "script_steps_unexecuted"}]
        put("play_path", "needs_human", obs["play_path"], source_times_ms=row_refs(unconfirmed),
            first_unexecuted_step=next((e["first_step"] for e in unconfirmed if "first_step" in e), None),
            unconfirmed_steps=[e["step"] for e in unconfirmed if "step" in e])
    failed = [k for k, v in checks.items() if v["status"] == "failed"]
    required = ("boot", "response", "cta", "stable") + (("destination",) if expected else ())
    gaps = [k for k in required if checks[k]["status"] == "needs_human"]
    if path_incomplete:
        gaps.append("play_path")
    status = "issues_found" if failed else ("needs_replay" if gaps else "review_material_ready")
    scores = {
        k: (0 if v["status"] == "failed" else (2 if v["warning"] else 5) if v["status"] == "passed" else None)
        for k, v in checks.items()
    }

    if representative:
        time = representative["source_ms"] / 1000
        before = first is None or representative["source_ms"] < first
        linked = representative.get("action_id") and representative.get("trusted_input")
        # The automated label never asserts endcard merely from an action index.
        if checks.get("cta", {}).get("reason") == "page_end_rule_requested_store":
            line = "终场自动请求商店（已拦截）"
        elif checks.get("cta", {}).get("reason") == "observed_store_request":
            line = "页面请求了商店（已拦截）"
        elif linked:
            line = "操作触发 CTA（已拦截）"
        else:
            line = "未操作时请求跳转" if before else "观察到跳转请求，来源待核"
        if representative.get("action_id") == "a1" and linked:
            line = "首触触发 CTA（已拦截）"
        line2 = representative["api"]
        if representative["scope"] == "mock_container":
            line2 += " · 模拟渠道"
        label = f"{line} · {time:.1f}s\n{line2}\n"
        primary_target = representative.get("target")
        if is_store(primary_target):
            label += short_store(primary_target) + "\n未打开商店"
            if expected and primary_target == expected:
                label += " · 参数匹配"
            elif expected and linked:
                label += " · 参数与期望不一致"
        else:
            label += "实际目的地未验证"
        other_early = next((e for e in unintended if e is not representative), None)
        if other_early:
            label = f"另有加载/首触请求 · {other_early['source_ms'] / 1000:.1f}s\n" + label
    else:
        rule = checks.get("end_rule", {})
        if rule.get("reason") == "end_rule_without_store_request":
            label = "终场条件已触发\n没有商店请求"
        elif rule.get("reason") == "auto_redirect_missing":
            label = "缺少自动跳转\n应在成功、失败 3 次或约 30 秒后请求商店"
        elif rule.get("reason") in {"idle_end_before_play", "play_not_engaged"}:
            label = "这次没有打进有效操作\n不能据此判断页面缺少自动跳转"
        else:
            label = "本次未验证 CTA\n" + (
                "窗口内未确认首屏" if obs["boot_ms"] is None else "未观察到跳转 · 需补验目标动作"
            )
    return {"checks": checks, "machine_scores": scores, "failed_checks": failed,
            "coverage_gaps": gaps, "review_status": status, "caption": label}
