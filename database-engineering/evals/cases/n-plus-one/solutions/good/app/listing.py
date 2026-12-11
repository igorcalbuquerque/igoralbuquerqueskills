from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models import Project, Tag, Task


def list_projects(session: Session, account_id: int, page: int = 1, per_page: int = 20, tag: str | None = None) -> list[dict]:
    query = select(Project).where(Project.account_id == account_id)
    if tag is not None:
        query = query.where(Project.tags.any(Tag.name == tag))
    projects = session.scalars(
        query.order_by(Project.updated_at.desc(), Project.id).offset((page - 1) * per_page).limit(per_page)
        .options(joinedload(Project.owner), selectinload(Project.tags))).all()
    ids = [p.id for p in projects]
    counts = {row.project_id: row for row in session.execute(
        select(Task.project_id, func.count().label("total"), func.count().filter(Task.done.is_(False)).label("open"))
        .where(Task.project_id.in_(ids)).group_by(Task.project_id))}
    ranked = select(Task.id, func.row_number().over(partition_by=Task.project_id, order_by=(Task.due_at, Task.id)).label("n")).where(
        Task.project_id.in_(ids), Task.done.is_(False), Task.due_at.is_not(None)).subquery()
    next_tasks = {t.project_id: t for t in session.scalars(
        select(Task).join(ranked, ranked.c.id == Task.id).where(ranked.c.n == 1).options(joinedload(Task.assignee)))}
    result = []
    for project in projects:
        count, task = counts.get(project.id), next_tasks.get(project.id)
        result.append({
            "id": project.id,
            "name": project.name,
            "owner": project.owner.name if project.owner else None,
            "tags": [t.name for t in project.tags],
            "tasks": count.total if count else 0,
            "open_tasks": count.open if count else 0,
            "next_task": task and {
                "title": task.title,
                "due_at": task.due_at.isoformat(),
                "assignee": task.assignee.name if task.assignee else None,
            },
        })
    return result
