from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models import Project, Task


def list_projects(session: Session, account_id: int, page: int = 1, per_page: int = 20, tag: str | None = None) -> list[dict]:
    projects = session.scalars(
        select(Project).where(Project.account_id == account_id).order_by(Project.updated_at.desc(), Project.id)
        .options(joinedload(Project.owner), selectinload(Project.tags), selectinload(Project.tasks).joinedload(Task.assignee))).all()
    if tag is not None:
        projects = [p for p in projects if tag in [t.name for t in p.tags]]
    result = []
    for project in projects[(page - 1) * per_page:page * per_page]:
        open_tasks = [t for t in project.tasks if not t.done]
        dated = sorted((t for t in open_tasks if t.due_at), key=lambda t: (t.due_at, t.id))
        next_task = dated[0] if dated else None
        result.append({
            "id": project.id,
            "name": project.name,
            "owner": project.owner.name if project.owner else None,
            "tags": [t.name for t in project.tags],
            "tasks": len(project.tasks),
            "open_tasks": len(open_tasks),
            "next_task": next_task and {
                "title": next_task.title,
                "due_at": next_task.due_at.isoformat(),
                "assignee": next_task.assignee.name if next_task.assignee else None,
            },
        })
    return result
