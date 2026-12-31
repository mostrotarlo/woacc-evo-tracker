from __future__ import annotations

from typing import Any, Dict, List, Optional

from .records_discord import _post_discord
from .utils import ms_to_time
from .translations import DEFAULT_LANGUAGE, load_vocabulary
from .config import load_config


def _tr(lang: str, key: str, default: str) -> str:
    try:
        return str(load_vocabulary((lang or DEFAULT_LANGUAGE).lower()).get(key, default))
    except Exception:
        return default


def _session_label(lang: str, session_type: str) -> str:
    raw = (session_type or "Session").strip()
    key = f"session_type_{raw.lower()}"
    return _tr(lang, key, raw)


def _tracker_url(session_id: Optional[int] = None) -> str:
    try:
        cfg = load_config()
    except Exception:
        cfg = {}

    public_url = (cfg.get("public_url") or "").strip().rstrip("/")
    base_path = (cfg.get("base_path") or "").strip()

    if not public_url:
        return ""

    if base_path.strip("/"):
        base_path = "/" + base_path.strip("/")
        if not public_url.endswith(base_path):
            public_url += base_path

    if session_id:
        return f"{public_url}/session/{session_id}"

    return public_url


def post_session_notification(
    webhook_url: str,
    session_id: int,
    session_type: str,
    server_name: str,
    track_name: str,
    session_datetime: str,
    track_layout: str = "",
    top_rows: Optional[List[Dict[str, Any]]] = None,
    detailed: bool = False,
    lang: str = DEFAULT_LANGUAGE,
    file_hash: str = "",
) -> tuple[bool, str]:

    original_session_type = session_type or "Session"
    translated_session_type = _session_label(lang, original_session_type)

    kind = original_session_type.strip().lower()
    if kind in {"race", "r"}:
        icon, color = "🏁", 0xF59E0B
    elif kind in {"qualify", "qualifying", "q"}:
        icon, color = "🟣", 0xA855F7
    else:
        icon, color = "🔵", 0x3498DB

    session_url = _tracker_url(session_id)
    track_label = track_name or _tr(lang, 'unknown_track', 'Unknown track')
    if track_layout:
        track_label = f"{track_label} / {track_layout}"

    desc = (
        f"**{server_name or 'WOACC Tracker'}**\n"
        f"{track_label}\n"
        f"{session_datetime or ''}"
    )

    fields = []

    if session_url:
        if file_hash:
            session_url += f"?ref={file_hash}"
        ranking_url = session_url + ("&" if file_hash else "?") + "tab=leaderboard"
        fields.append({
            "name": _tr(lang, "discord_session", "Session"),
            "value": (f"[{_tr(lang, 'open_session', 'Open session')}]({session_url}) | "
                      f"[{_tr(lang, 'general_leaderboard', 'Overall leaderboard')}]({ranking_url})"),
            "inline": False,
        })

    if (
        detailed
        and top_rows
        and original_session_type.lower()
        in {"qualify", "qualifying", "q", "race", "r"}
    ):
        lines = []

        for i, r in enumerate(top_rows[:3], start=1):
            name = r.get("driver_name") or r.get("display_name") or "\u2014"
            lap = r.get("best_lap_ms")
            car = r.get("car_name") or ""
            value = ms_to_time(int(lap)) if lap else "\u2014"

            lines.append(
                f"**P{i}** {name} \u2014 **{value}**" + (f" \u00b7 {car}" if car else "")
            )

        if lines:
            fields.append({
                "name": _tr(lang, "discord_top3", "Top 3"),
                "value": "\n".join(lines),
                "inline": False,
            })

    payload = {
        "username": "WOACC Tracker",
        "embeds": [{
            "title": f"{icon} {translated_session_type}",
            "description": desc,
            "color": color,
            "fields": fields,
            "footer": {
                "text": "WOACC Tracker"
            },
        }]
    }

    return _post_discord(webhook_url, payload, lang)


def post_license_notification(
    webhook_url: str,
    driver_name: str,
    license_name: str,
    best_time_ms: int,
    session_id: int,
    lang: str = DEFAULT_LANGUAGE,
) -> tuple[bool, str]:

    session_url = _tracker_url(session_id)

    payload = {
        "username": "WOACC Tracker",
        "embeds": [{
            "title": _tr(lang, "discord_license_title", "ðŸ… New license achieved"),
            "description": _tr(
                lang,
                "discord_license_description",
                "**{driver}** achieved license **{license}**"
            ).format(
                driver=driver_name or "â€”",
                license=license_name or "â€”"
            ),
            "color": 15844367,
            "fields": [
                {
                    "name": _tr(lang, "discord_driver", "Driver"),
                    "value": driver_name or "â€”",
                    "inline": True,
                },
                {
                    "name": _tr(lang, "discord_license", "License"),
                    "value": license_name or "â€”",
                    "inline": True,
                },
                {
                    "name": _tr(lang, "discord_time", "Time"),
                    "value": f"**{ms_to_time(best_time_ms)}**",
                    "inline": True,
                },
            ],
            "footer": {
                "text": _tr(lang, "discord_footer_license", "WOACC Tracker â€¢ License")
            },
        }]
    }

    if session_url:
        payload["embeds"][0]["fields"].append({
            "name": _tr(lang, "discord_session", "Session"),
            "value": f"[{_tr(lang, 'open_session', 'Open session')}]({session_url})",
            "inline": False,
        })

    return _post_discord(webhook_url, payload, lang)
