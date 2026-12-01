import time
from uuid import uuid4

from sqlalchemy import delete, insert, select, update

from .db import confirmations, limits, messages, runs, sessions, steps, tickets, upsert, utc_now
from .security import APIError, missing


class StateRepository:
    def __init__(self, db):
        self.db = db

    async def read(self, statement):
        async with self.db.connect() as connection:
            return [dict(row) for row in (await connection.execute(statement)).mappings()]

    async def write(self, statement):
        async with self.db.begin() as connection:
            await connection.execute(statement)

    async def rate(self, bucket, maximum):
        minute = int(time.time()) // 60
        async with self.db.begin() as connection:
            statement = upsert(connection, limits).values(bucket=bucket, minute=minute, count=1)
            statement = statement.on_conflict_do_update(
                index_elements=[limits.c.bucket, limits.c.minute],
                set_={"count": limits.c.count + 1},
                where=limits.c.count < maximum,
            ).returning(limits.c.count)
            count = (await connection.execute(statement)).scalar_one_or_none()
            if count is None:
                raise APIError(429, "rate_limited", "Try again in the next minute")
            # Opportunistic bounded-frequency cleanup, also available to a scheduled maintenance job.
            if count == 1 and minute % 10 == 0:
                await connection.execute(delete(limits).where(limits.c.minute < minute - 10))

    async def session(self, owner, session_id):
        rows = await self.read(select(sessions).where(
            sessions.c.session_id == session_id, sessions.c.customer_id == owner))
        if not rows:
            raise missing()
        return rows[0]

    async def run(self, owner, run_id):
        rows = await self.read(select(runs).join(sessions).where(
            runs.c.run_id == run_id, sessions.c.customer_id == owner))
        if not rows:
            raise missing()
        return rows[0]

    async def start(self, owner, session_id, question, request_id):
        run_id = uuid4().hex
        async with self.db.begin() as connection:
            await connection.execute(upsert(connection, sessions).values(
                customer_id=owner, session_id=session_id, created_at=utc_now(),
            ).on_conflict_do_nothing())
            real_owner = (await connection.execute(select(sessions.c.customer_id).where(
                sessions.c.session_id == session_id
            ))).scalar_one()
            if real_owner != owner:
                raise missing()
            await connection.execute(insert(runs).values(
                run_id=run_id, session_id=session_id, created_at=utc_now(),
                status="running", request_id=request_id,
            ))
            await connection.execute(insert(messages).values(run_id=run_id, role="customer", body=question))
        return run_id

    async def finish(self, run_id, status, intent, duration_ms, answer=None, confirmation=None, order_number=None):
        async with self.db.begin() as connection:
            await connection.execute(update(runs).where(runs.c.run_id == run_id).values(
                status=status, intent=intent, duration_ms=duration_ms, order_number=order_number))
            if answer is not None:
                await connection.execute(insert(messages).values(run_id=run_id, role="assistant", body=answer))
            if confirmation:
                await connection.execute(insert(confirmations).values(run_id=run_id, **confirmation))

    async def event(self, run_id, kind, name, status="ok", duration_ms=None, policy_ids=()):
        await self.write(insert(steps).values(run_id=run_id, kind=kind, name=name,
                                              status=status, duration_ms=duration_ms,
                                              policy_ids=list(policy_ids)))

    async def list_runs(self, owner, session_id, page):
        await self.session(owner, session_id)
        return await self.read(select(runs).where(runs.c.session_id == session_id)
                               .order_by(runs.c.created_at.desc(), runs.c.run_id).offset(page.offset).limit(page.limit))

    async def list_messages(self, owner, session_id, page):
        await self.session(owner, session_id)
        return await self.read(select(messages).join(runs).where(runs.c.session_id == session_id)
                               .order_by(messages.c.message_id).offset(page.offset).limit(page.limit))

    async def conversation(self, owner, session_id, run_id):
        await self.session(owner, session_id)
        return await self.read(select(runs.c.order_number).where(
            runs.c.session_id == session_id, runs.c.run_id != run_id, runs.c.status == "completed",
        ).order_by(runs.c.created_at.desc()).limit(1))

    async def list_steps(self, owner, run_id, page, only_tools):
        await self.run(owner, run_id)
        query = select(steps).where(steps.c.run_id == run_id)
        if only_tools:
            query = query.where(steps.c.kind == "tool")
        return await self.read(query.order_by(steps.c.step_id).offset(page.offset).limit(page.limit))

    async def confirmation(self, owner, confirmation_id, session_id=None):
        query = select(confirmations, runs.c.session_id).select_from(
            confirmations.join(runs, confirmations.c.run_id == runs.c.run_id)
            .join(sessions, runs.c.session_id == sessions.c.session_id)
        ).where(
            confirmations.c.confirmation_id == confirmation_id, sessions.c.customer_id == owner)
        if session_id:
            query = query.where(runs.c.session_id == session_id)
        rows = await self.read(query)
        if not rows:
            raise missing()
        return rows[0]

    async def approve_confirmation(self, proposal):
        now = int(time.time())
        if proposal["approved_at"] is not None:
            return
        if proposal["expires_at"] <= now:
            raise APIError(409, "confirmation_expired", "Ask for a new confirmation")
        await self.write(update(confirmations).where(
            confirmations.c.confirmation_id == proposal["confirmation_id"],
            confirmations.c.approved_at.is_(None),
        ).values(approved_at=now))

    async def ticket(self, owner, ticket_id):
        rows = await self.read(select(tickets).where(
            tickets.c.customer_id == owner, tickets.c.ticket_id == ticket_id))
        return rows[0] if rows else None

    async def replay(self, owner, action, key, order_number, subject):
        rows = await self.read(select(tickets).where(
            tickets.c.customer_id == owner, tickets.c.action == action, tickets.c.idempotency_key == key))
        if not rows:
            return None
        ticket = rows[0]
        if (ticket["order_number"], ticket["subject"]) != (order_number, subject):
            raise APIError(409, "idempotency_conflict", "This key is already bound to another request")
        return ticket

    async def queue(self, owner, action, key, order_number, subject, request_id):
        async with self.db.begin() as connection:
            await connection.execute(upsert(connection, tickets).values(
                ticket_id=f"TKT-{uuid4().hex}", customer_id=owner, action=action,
                idempotency_key=key, order_number=order_number, subject=subject,
                status="requested" if action != "ticket" else "open",
                request_id=request_id, created_at=utc_now(),
            ).on_conflict_do_nothing())
        replay = await self.replay(owner, action, key, order_number, subject)
        if replay:
            return replay
        raise APIError(409, "pending_request", "A request for this action already exists")

    async def healthy(self):
        await self.read(select(sessions.c.session_id).limit(1))
        return True
