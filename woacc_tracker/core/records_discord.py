import json
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from .translations import DEFAULT_LANGUAGE, load_vocabulary
from .utils import ms_to_time


def _tr(lang: str, key: str, default: str) -> str:
    vocab = load_vocabulary((lang or DEFAULT_LANGUAGE).lower())
    return str(vocab.get(key, default))


def _post_discord(webhook_url: str, payload: Dict[str, Any], lang: str = DEFAULT_LANGUAGE) -> tuple[bool, str]:
    webhook_url = (webhook_url or "").strip()

    if not webhook_url:
        return False, _tr(lang, "discord_missing_webhook", "missing webhook")

    if not webhook_url.startswith("https://discord.com/api/webhooks/"):
        return False, _tr(lang, "discord_invalid_webhook", "invalid webhook")

    data = json.dumps(payload).encode("utf-8")

    req = urllib.request.Request(
        webhook_url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "WOACC-Tracker/1.1",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            code = getattr(resp, "status", resp.getcode())
            if 200 <= code < 300:
                return True, _tr(lang, "discord_announced", "announced")
            return False, f"Discord HTTP {code}"

    except urllib.error.HTTPError as e:
        return False, f"Discord HTTP {e.code}"

    except urllib.error.URLError as e:
        return False, f"Discord URL Error: {e.reason}"

    except Exception as exc:
        return False, str(exc)


def _format_conditions(conditions: Optional[Dict[str, Any]], lang: str = DEFAULT_LANGUAGE) -> str:
    if not conditions:
        return ""

    parts = []
    precipitation = conditions.get("precipitation")
    wetness = conditions.get("initial_global_wetness")
    try:
        is_rain = precipitation is not None and float(precipitation) > 0
    except (TypeError, ValueError):
        is_rain = False
    try:
        is_wet = is_rain or (wetness is not None and float(wetness) > 0)
    except (TypeError, ValueError):
        is_wet = is_rain
    parts.append("WET" if is_wet else "DRY")
    if is_rain:
        try:
            parts.append(f"RAIN {float(precipitation):.2f}")
        except (TypeError, ValueError):
            parts.append("RAIN")

    weather = conditions.get("weather_type") or ""
    if weather:
        parts.append(str(weather))

    temp = conditions.get("ambient_temperature_c")
    if temp is not None:
        try:
            parts.append(f"{float(temp):.1f}C")
        except (TypeError, ValueError):
            pass

    grip = conditions.get("track_grip")
    grip_label = conditions.get("initial_grip_label") or ""
    if grip is not None:
        try:
            parts.append(f"G {float(grip):.2f}")
        except (TypeError, ValueError):
            pass
    elif grip_label:
        parts.append(f"{_tr(lang, 'track_grip', 'Track grip')} {grip_label}")

    if wetness is not None:
        try:
            parts.append(f"WET {float(wetness):.2f}")
        except (TypeError, ValueError):
            pass

    wind = conditions.get("wind_speed_m_s")
    if wind is not None:
        try:
            parts.append(f"WIND {float(wind):.1f}")
        except (TypeError, ValueError):
            pass

    return " | ".join(parts)


def post_discord_record(
    webhook_url: str,
    announce_name: str,
    track_name: str,
    track_layout: str,
    driver_name: str,
    car_name: str,
    lap_ms: int,
    session_type: str,
    session_datetime: str,
    old_lap_ms: Optional[int] = None,
    conditions: Optional[Dict[str, Any]] = None,
    lang: str = DEFAULT_LANGUAGE,
) -> tuple[bool, str]:

    track_label = f"{track_name}{(' / ' + track_layout) if track_layout else ''}"
    title = (
        _tr(lang, "discord_first_record_title", "First event record")
        if old_lap_ms is None
        else _tr(lang, "discord_new_record_title", "New track record")
    )

    description = _tr(
        lang,
        "discord_record_description",
        "**{driver}** set a new benchmark on **{track}**",
    ).format(driver=driver_name, track=track_label)

    fields = [
        {"name": _tr(lang, "discord_event", "Event"), "value": announce_name or "WOACC Tracker", "inline": False},
        {"name": _tr(lang, "discord_track", "Track"), "value": track_label, "inline": True},
        {"name": _tr(lang, "discord_time", "Time"), "value": f"**{ms_to_time(lap_ms)}**", "inline": True},
        {"name": _tr(lang, "discord_driver", "Driver"), "value": driver_name or "-", "inline": True},
        {"name": _tr(lang, "discord_car", "Car"), "value": car_name or "-", "inline": True},
        {"name": _tr(lang, "discord_session", "Session"), "value": session_type or "-", "inline": True},
        {"name": _tr(lang, "discord_date", "Date"), "value": session_datetime or "-", "inline": True},
    ]

    if old_lap_ms:
        improvement = old_lap_ms - lap_ms
        fields.append({"name": _tr(lang, "discord_previous_record", "Previous record"), "value": ms_to_time(old_lap_ms), "inline": True})
        fields.append({"name": _tr(lang, "discord_improvement", "Improvement"), "value": f"-{improvement / 1000:.3f}s", "inline": True})

    condition_text = _format_conditions(conditions, lang)
    if condition_text:
        fields.append({"name": _tr(lang, "conditions", "Conditions"), "value": condition_text, "inline": False})

    payload = {
        "username": "WOACC Tracker",
        "embeds": [
            {
                "title": title,
                "description": description,
                "color": 3068284,
                "fields": fields,
                "footer": {
                    "text": "WOACC Tracker - Record Event",
                },
            }
        ],
    }

    return _post_discord(webhook_url, payload, lang)


