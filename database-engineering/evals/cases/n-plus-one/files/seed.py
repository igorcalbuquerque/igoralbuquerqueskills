import random
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models import Base, Project, Tag, Task, User


def seed(engine, projects=60, max_tasks=12, seed=1):
    rng = random.Random(seed)
    Base.metadata.create_all(engine)
    now = datetime(2026, 5, 1)
    with Session(engine) as s:
        users = [User(name=f"User {i}") for i in range(8)]
        tags = [Tag(name=n) for n in ("api", "billing", "mobile", "search", "web")]
        s.add_all(users + tags)
        for i in range(projects):
            p = Project(account_id=1 + (i % 10 == 9), name=f"Project {i}", updated_at=now - timedelta(days=rng.randint(0, projects // 4)),
                        owner=rng.choice([*users, None]), tags=rng.sample(tags, rng.randint(0, 4)))
            for t in range(rng.choice([0, 1, rng.randint(0, max_tasks)])):
                p.tasks.append(Task(title=f"Task {i}-{t}", done=rng.random() < 0.4, assignee=rng.choice([*users, None]),
                                    due_at=now + timedelta(days=rng.randint(0, 5)) if rng.random() < 0.7 else None))
            s.add(p)
        s.commit()


if __name__ == "__main__":
    Path("app.db").unlink(missing_ok=True)
    seed(create_engine("sqlite:///app.db"))
