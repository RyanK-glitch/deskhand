"""Calendar, Reminders, and whatever is open right now in Word and Excel.

Values are always passed to scripts as arguments and never pasted into script source, so text
from the model cannot become code.
"""

import json
import subprocess
from datetime import datetime, timedelta
from typing import Annotated

from pydantic import AfterValidator, Field

from ..registry import Context, ToolError, tool


def osascript(source: str, *args, language: str = "AppleScript", timeout: int = 40) -> str:
    try:
        r = subprocess.run(["osascript", "-l", language, "-", *map(str, args)], input=source, capture_output=True,
                           text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ToolError("the app did not respond. macOS may be waiting for you to allow access.") from None
    if r.returncode:
        if "-1743" in r.stderr or "not allowed" in r.stderr.lower():
            raise ToolError("macOS blocked this. Allow it in System Settings > Privacy & Security > Automation.")
        raise ToolError(r.stderr.strip().split("execution error: ")[-1][:200] or "the app returned an error")
    return r.stdout.strip()


def _iso(value: str) -> str:
    datetime.fromisoformat(value)
    return value


When = Annotated[str, AfterValidator(_iso)]


def local(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt


def date_args(dt: datetime) -> list[int]:
    return [dt.year, dt.month, dt.day, dt.hour * 3600 + dt.minute * 60]


# Dates are built from numbers because AppleScript date strings depend on the Mac's region settings.
MAKE_DATE = """
on makeDate(y, m, d, s)
  set x to current date
  set day of x to 1
  set year of x to (y as integer)
  set month of x to (m as integer)
  set day of x to (d as integer)
  set time of x to (s as integer)
  return x
end makeDate
"""
REMINDER = MAKE_DATE + """
on run argv
  set due to makeDate(item 2 of argv, item 3 of argv, item 4 of argv, item 5 of argv)
  tell application "Reminders"
    set r to make new reminder with properties {name:(item 1 of argv), due date:due, remind me date:due}
    return id of r
  end tell
end run
"""
EVENT = MAKE_DATE + """
on run argv
  set startAt to makeDate(item 2 of argv, item 3 of argv, item 4 of argv, item 5 of argv)
  set endAt to startAt + ((item 6 of argv) as integer) * minutes
  tell application "Calendar"
    set target to first calendar whose writable is true
    tell target
      set e to make new event with properties {summary:(item 1 of argv), start date:startAt, end date:endAt}
      set location of e to (item 7 of argv)
      set description of e to (item 8 of argv)
    end tell
    return (name of target)
  end tell
end run
"""
AGENDA = MAKE_DATE + """
on run argv
  set fromDate to makeDate(item 1 of argv, item 2 of argv, item 3 of argv, 0)
  set toDate to fromDate + ((item 4 of argv) as integer) * days
  set out to ""
  tell application "Calendar"
    repeat with c in calendars
      repeat with e in (every event of c whose start date >= fromDate and start date < toDate)
        set s to start date of e
        set out to out & (year of s) & tab & ((month of s) as integer) & tab & (day of s) & tab
        set out to out & (time of s) & tab & (summary of e) & linefeed
      end repeat
    end repeat
  end tell
  return out
end run
"""


@tool(effect="create", toolset="calendar", keywords="remind reminder me to alert notify later don't forget")
def set_reminder(message: str, remind_at: Annotated[When, Field(description="ISO 8601 local datetime")]):
    """Set a reminder in the Reminders app."""
    due = local(remind_at)
    if due < datetime.now() - timedelta(minutes=2):
        raise ToolError(f"{remind_at} is in the past")
    rid = osascript(REMINDER, message, *date_args(due))
    return {"status": "scheduled", "reminder_id": rid[-12:], "remind_at": due.isoformat(timespec="minutes")}


def _preview_event(args: dict, ctx: Context) -> str:
    start = local(args["start_time"])
    lines = [args.get("title", ""), f"{start:%A %d %B %Y, %H:%M} for {args.get('duration_minutes', 60)} minutes"]
    return "\n".join(lines + [args[k] for k in ("location", "notes") if args.get(k)])


@tool(effect="act", toolset="calendar", preview=_preview_event,
      keywords="calendar event meeting appointment schedule book call add to calendar")
def create_calendar_event(
    title: str,
    start_time: Annotated[When, Field(description="ISO 8601 local datetime, e.g. '2026-11-19T15:00:00'")],
    duration_minutes: Annotated[int, Field(ge=5, le=1440)] = 60,
    location: str | None = None,
    notes: str | None = None,
):
    """Add an event to the Calendar app."""
    start = local(start_time)
    name = osascript(EVENT, title, *date_args(start), duration_minutes, location or "", notes or "")
    return {"status": "created", "calendar": name, "title": title, "start_time": start.isoformat(timespec="minutes")}


@tool(toolset="calendar", private=True, untrusted=True,
      keywords="calendar agenda schedule what is on today tomorrow week meetings events am i free busy")
def list_calendar_events(start_date: Annotated[When, Field(description="YYYY-MM-DD")],
                         days: Annotated[int, Field(ge=1, le=31)] = 1):
    """List events in the Calendar app."""
    d = local(start_date)
    events = []
    for line in osascript(AGENDA, d.year, d.month, d.day, days, timeout=60).splitlines():
        y, m, day, secs, title = line.split("\t", 4)
        at = datetime(int(y), int(m), int(day)) + timedelta(seconds=int(secs))
        events.append({"title": title, "start_time": at.isoformat(timespec="minutes")})
    return {"events": sorted(events, key=lambda e: e["start_time"])}


ACTIVE_EXCEL = """
function run() {
  const app = Application("Microsoft Excel");
  if (!app.running()) return JSON.stringify({error: "Excel is not open"});
  if (app.workbooks.length === 0) return JSON.stringify({error: "no workbook is open in Excel"});
  const s = app.selection;
  let v = s.value();
  if (!Array.isArray(v)) v = [[v]];
  return JSON.stringify({workbook: app.activeWorkbook.name(), sheet: app.activeSheet.name(),
    range: s.getAddress(), rows: v.length, values: v.slice(0, 60).map(r => r.slice(0, 20))});
}
"""
ACTIVE_WORD = """
function run() {
  const app = Application("Microsoft Word");
  if (!app.running()) return JSON.stringify({error: "Word is not open"});
  if (app.documents.length === 0) return JSON.stringify({error: "no document is open in Word"});
  const d = app.activeDocument;
  return JSON.stringify({document: d.name(), text: d.textObject.content().replace(/\\r/g, "\\n")});
}
"""


def _active(script: str) -> dict:
    data = json.loads(osascript(script, language="JavaScript"))
    if "error" in data:
        raise ToolError(data["error"])
    return data


@tool(toolset="office", private=True, untrusted=True,
      keywords="excel selected selection highlighted cells current open sheet active these")
def get_excel_selection():
    """Read the cells selected right now in the open Excel window."""
    return _active(ACTIVE_EXCEL)


@tool(toolset="office", private=True, untrusted=True,
      keywords="word current open active document writing on my screen this document")
def get_open_word_document():
    """Read the document open right now in Word."""
    data = _active(ACTIVE_WORD)
    return {"document": data["document"], "text": data["text"][:6000], "truncated": len(data["text"]) > 6000}


@tool(toolset="files", private=True, untrusted=True, keywords="clipboard copied copy paste what i copied")
def read_clipboard():
    """Read the text the user last copied."""
    text = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=5).stdout
    if not text.strip():
        raise ToolError("the clipboard has no text")
    return {"text": text[:6000], "truncated": len(text) > 6000}
