"""Facts and to-dos that outlive a chat."""

from typing import Annotated, Literal

from pydantic import Field

from ..db import now
from ..registry import Context, ToolError, tool


@tool(effect="create", toolset="memory", persists=True,
      keywords="remember note that keep in mind preference from now on always my name is i like")
def remember(fact: Annotated[str, Field(description="One short fact about the user", max_length=300)], ctx: Context):
    """Save a lasting fact or preference about the user for future chats."""
    ctx.db.run("INSERT OR IGNORE INTO memories(fact, created) VALUES(?,?)", fact.strip(), now())
    return {"status": "remembered", "fact": fact}


@tool(effect="act", toolset="memory", keywords="forget delete memory remove stop remembering")
def forget(fact: Annotated[str, Field(description="Words from the saved fact to delete", min_length=3)], ctx: Context):
    """Delete a saved fact about the user."""
    rows = [r for r in ctx.db.q("SELECT id, fact FROM memories") if fact.lower() in r["fact"].lower()]
    if not rows:
        raise ToolError("no saved fact matches that")
    for r in rows:
        ctx.db.run("DELETE FROM memories WHERE id=?", r["id"])
    return {"status": "forgotten", "facts": [r["fact"] for r in rows]}


@tool(effect="create", toolset="tasks", keywords="todo to-do add task list chore due")
def create_task(title: str, ctx: Context,
                due_date: Annotated[str | None, Field(description="YYYY-MM-DD", pattern=r"^\d{4}-\d{2}-\d{2}$")] = None,
                priority: Literal["low", "medium", "high"] = "medium"):
    """Add a task to the to-do list."""
    cur = ctx.db.run("INSERT INTO tasks(title,due_date,priority,created) VALUES(?,?,?,?)",
                     title, due_date, priority, now())
    return {"status": "created", "task_id": cur.lastrowid, "title": title, "due_date": due_date}


@tool(toolset="tasks", private=True, keywords="todo to-do what is on my list tasks pending due show")
def list_tasks(ctx: Context, include_done: bool = False):
    """Show the to-do list."""
    sql = "SELECT id AS task_id, title, due_date, priority, done FROM tasks {} ORDER BY done, due_date IS NULL, due_date"
    return {"tasks": ctx.db.q(sql.format("" if include_done else "WHERE done=0"))}


@tool(effect="create", toolset="tasks", keywords="todo to-do done finished mark complete check off task")
def complete_task(task_id: int, ctx: Context):
    """Mark a task as done. Get the task_id from list_tasks."""
    if not ctx.db.run("UPDATE tasks SET done=1 WHERE id=?", task_id).rowcount:
        raise ToolError(f"no task with id {task_id}")
    return {"status": "done", "task_id": task_id}
