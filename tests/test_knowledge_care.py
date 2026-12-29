"""Knowledge that stays right: no blank, repeated or conflicting entries, huge pastes really
learned, an Unanswered list without answered ones, and no saved answer to another question."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.knowledge import BotMiss, KnowledgeItem
from app.models.project import Project
from app.services.bot import embedder as embedder_mod
from app.services.bot import ingest
from app.services.bot.engine import answer
from app.services.bot.misses import group_misses, new_miss, question_key
from app.services.bot.wording import adds_nothing_to, asks_nothing, has_other_number, meaning
from tests.test_bot import (  # noqa: F401 - fixtures
    GEMINI,
    NOW_MS,
    WordHashEmbedder,
    _project,
    admin,
    arq_pool,
    fake_embedder,
    gemini_key,
)

QA = "/api/knowledge/qa"


def test_same_question_in_other_words() -> None:
    same = meaning("do you deliver to Pune?")
    assert same == meaning("Do you deliver to pune") == meaning("delivery to pune available?")
    assert same != meaning("Do you deliver to Delhi?")
    assert meaning("free delivery above 1,500") == meaning("is delivery free above 1500?")
    assert meaning("is delivery free above 1500?") != meaning("is delivery free above 500?")
    assert meaning("refund policy") != meaning("return policy")
    assert meaning("what is a funnel") != meaning("why use a funnel")


def test_words_a_saved_answer_does_not_have() -> None:
    saved = "What are your opening hours?\nWe open at 7 AM."
    assert adds_nothing_to("when do you open", saved)
    assert not adds_nothing_to("are you open on sunday", saved)
    assert has_other_number("free above 500?", "Free above 1500?")
    assert not has_other_number("free above 1,500?", "Free above 1500?")


@pytest.mark.parametrize(
    ("text", "nothing"),
    [
        ("raise a ticket", True),
        ("I have a question", True),
        ("can I talk to a human please", True),
        ("connect me to support", True),
        ("is there a mobile app?", False),
        ("how do I raise a ticket", False),
        ("I have a question about refunds", False),
        ("do you have support?", False),
        ("do you sell gift cards", False),
        ("", False),
    ],
)
def test_requests_for_a_person_are_not_questions(text: str, nothing: bool) -> None:
    assert asks_nothing(text) is nothing


def test_hindi_words_that_differ_in_a_vowel_sign_stay_apart() -> None:
    assert question_key("दिन?") != question_key("दान?")
    assert question_key("दिन।") == question_key("दिन")


async def test_blank_and_repeated_questions_are_refused(
    admin: AsyncClient, arq_pool: AsyncMock  # noqa: F811
) -> None:
    assert (await admin.post(QA, json={"question": "  ", "answer": " "})).status_code == 400
    first = await admin.post(
        QA, json={"question": "Do you ship?\x00", "answer": "Yes", "alt_questions": ["shipping?"]}
    )
    assert first.status_code == 201 and first.json()["question"] == "Do you ship?"
    for again in ("do you SHIP", "Shipping"):
        r = await admin.post(QA, json={"question": again, "answer": "No"})
        assert r.status_code == 409 and "“Yes”" in r.json()["detail"]
    # The team's own note on the same question is another answer for another reader.
    note = {"question": "Do you ship?", "answer": "x", "audience": "team"}
    team = await admin.post(QA, json=note)
    assert team.status_code == 201

    url = f"{QA}/{first.json()['id']}"
    assert (await admin.patch(url, json={"question": " ", "answer": "x"})).status_code == 400
    ok = await admin.patch(url, json={"question": "Do you ship?", "answer": "Yes, daily"})
    assert ok.status_code == 200
    other = await admin.post(QA, json={"question": "Refunds?", "answer": "7 days"})
    clash = {"question": "do you ship", "answer": "7 days"}
    assert (await admin.patch(f"{QA}/{other.json()['id']}", json=clash)).status_code == 409


async def test_bulk_paste_skips_what_is_saved(
    admin: AsyncClient, arq_pool: AsyncMock  # noqa: F811
) -> None:
    await admin.post(QA, json={"question": "Do you ship?", "answer": "Yes"})
    pairs = [("do you ship", "yes"), ("Do you ship", "No"), ("Hours?", "9 to 5"), ("hours", "9 to 5.")]
    r = await admin.post(
        f"{QA}/bulk", json={"items": [{"question": q, "answer": a} for q, a in pairs]}
    )
    assert r.status_code == 201 and r.json()["created"] == 1
    assert [s["same_answer"] for s in r.json()["skipped"]] == [True, False, True]
    assert len((await admin.get(QA)).json()) == 2


async def test_same_file_twice_is_noticed(
    admin: AsyncClient, db_session: AsyncSession, arq_pool: AsyncMock  # noqa: F811
) -> None:
    async def upload(name: str, content: bytes) -> tuple[int, int]:
        r = await admin.post("/api/knowledge/docs", files={"file": (name, content)})
        return r.status_code, r.json().get("id", 0)

    code, doc_id = await upload("a.txt", b"Open at 7.")
    assert code == 201
    await ingest.ingest_document(db_session, doc_id)
    assert (await upload("A.txt", b"Open at 8."))[0] == 409  # a newer version: Update file
    assert (await upload("copy of a.txt", b"Open at 7."))[0] == 409
    assert (await upload("b.txt", b"Open at 8."))[0] == 201
    code, broken = await upload("c.pdf", b"broken")
    await ingest.ingest_document(db_session, broken)
    assert (await upload("c.pdf", b"broken"))[0] == 201  # a failed one may be tried again


async def _paste(db: AsyncSession, project: Project, count: int) -> None:
    db.add_all(
        KnowledgeItem(
            project_id=project.id, kind="qa", question=f"item {i}?", answer=f"a{i}",
            alt_questions=[f"other {i}"], updated_at_ms=NOW_MS,
        )
        for i in range(count)
    )
    await db.commit()


async def _left(db: AsyncSession) -> int:
    query = select(func.count()).where(KnowledgeItem.embedding.is_(None))
    return int(await db.scalar(query.select_from(KnowledgeItem)) or 0)


async def test_huge_paste_is_saved_as_it_goes(db_session: AsyncSession) -> None:
    project = await _project(db_session)
    project_id = project.id
    await _paste(db_session, project, 250)

    class Dies(WordHashEmbedder):
        calls = 0

        def embed(self, texts, kind):  # type: ignore[no-untyped-def]
            Dies.calls += 1
            if Dies.calls > 2:
                raise RuntimeError("the server restarted")
            return super().embed(texts, kind)

    embedder_mod.set_embedder(Dies())
    with pytest.raises(RuntimeError):
        await ingest.embed_pending_items(db_session, project_id)
    await db_session.rollback()
    assert await _left(db_session) == 150  # the first hundred are kept

    embedder_mod.set_embedder(WordHashEmbedder())
    assert await ingest.embed_recent_items(db_session, project_id) == 20  # a test doesn't wait
    assert await ingest.embed_pending_items(db_session, project_id) == 130
    assert await _left(db_session) == 0


async def test_only_one_pass_runs_and_one_waits() -> None:
    running = asyncio.Event()
    batches = 0

    async def batch(_db: object, _project_id: int, _limit: int) -> int:
        nonlocal batches
        batches += 1
        await running.wait()
        return 0

    with patch.object(ingest, "_embed_batch", new=batch):
        passes = [asyncio.create_task(ingest.embed_pending_items(None, 987)) for _ in range(10)]  # type: ignore[arg-type]
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert batches == 1 and sum(t.done() for t in passes) == 8
        running.set()
        await asyncio.gather(*passes)
    assert batches == 2


async def test_answer_edited_while_it_is_learned_is_learned_again(
    db_session: AsyncSession,
) -> None:
    project = await _project(db_session)
    await _paste(db_session, project, 1)
    real = asyncio.to_thread

    async def thread(fn, *args):  # type: ignore[no-untyped-def]
        out = await real(fn, *args)
        await db_session.execute(update(KnowledgeItem).values(updated_at_ms=NOW_MS + 1))
        return out

    with patch.object(ingest.asyncio, "to_thread", new=thread):
        assert await ingest.embed_recent_items(db_session, project.id) == 0
    assert await _left(db_session) == 1
    assert await ingest.embed_pending_items(db_session, project.id) == 1


async def test_answered_questions_leave_the_list(
    admin: AsyncClient, db_session: AsyncSession, arq_pool: AsyncMock  # noqa: F811
) -> None:
    project = await db_session.scalar(select(Project))
    assert project is not None
    asked = (
        "do you deliver to Pune?", "delivery to pune available?", "do you deliver to Delhi?",
        "raise a ticket", "Do you deliver to pune",
    )
    for q in asked:
        db_session.add(await new_miss(db_session, project.id, q, 0.8, "web", NOW_MS))
    await db_session.commit()
    groups = (await admin.get("/api/knowledge/misses/groups")).json()
    assert [(g["count"], len(g["keys"])) for g in groups] == [(3, 2), (1, 1)]

    async def learn(question: str, audience: str) -> list[str]:
        body = {"question": question, "answer": "Yes.", "audience": audience}
        assert (await admin.post(QA, json=body)).status_code == 201
        await ingest.embed_pending_items(db_session, project.id)
        return [g["question"] for g in (await admin.get("/api/knowledge/misses/groups")).json()]

    assert len(await learn("Do you deliver to Pune?", "team")) == 2  # customers can't get it
    assert await learn("Do you deliver to Pune?", "everyone") == ["do you deliver to Delhi?"]


async def test_clearing_a_group_clears_every_wording(
    admin: AsyncClient, db_session: AsyncSession  # noqa: F811
) -> None:
    project = await db_session.scalar(select(Project))
    assert project is not None
    for q in ("gift cards?", "do you have a gift card"):
        db_session.add(await new_miss(db_session, project.id, q, 0.8, "web", NOW_MS))
    await db_session.commit()
    [group] = group_misses(list(await db_session.scalars(select(BotMiss))))
    body = {"key": group["key"], "keys": group["keys"]}
    r = await admin.post("/api/knowledge/misses/groups/dismiss", json=body)
    assert r.status_code == 204
    assert list(await db_session.scalars(select(BotMiss))) == []


async def test_saved_answer_is_not_given_to_another_question(
    db_session: AsyncSession, gemini_key: None  # noqa: F811
) -> None:
    project = await _project(db_session, bot_threshold=0.0)
    db_session.add(
        KnowledgeItem(
            project_id=project.id, kind="qa", question="Is delivery free above 1500 rupees?",
            answer="Yes, it is free.", updated_at_ms=NOW_MS,
        )
    )
    await db_session.commit()
    await ingest.embed_pending_items(db_session, project.id)

    async def ask(text: str, gemini: str | None) -> tuple[str, str]:
        with patch(GEMINI, new=AsyncMock(return_value=gemini)):
            reply = await answer(db_session, project, [{"role": "lead", "text": text}], text)
        assert reply is not None
        return reply.source, reply.text

    assert await ask("is delivery free above 1,500 rupees", "x") == ("qa", "Yes, it is free.")
    assert await ask("is delivery free above 500 rupees", "No, from 1500.") == (
        "ai", "No, from 1500.",
    )
    # Gemini away: a person answers rather than a "yes" about another amount.
    assert (await ask("is delivery free above 500 rupees", None))[0] != "qa"


async def test_test_box_remembers_the_conversation(
    admin: AsyncClient, arq_pool: AsyncMock  # noqa: F811
) -> None:
    earlier = [{"role": "lead", "text": "Slack?"}, {"role": "bot", "text": "Yes."}]
    r = await admin.post(
        "/api/knowledge/test", json={"question": "how do I set that up?", "earlier": earlier}
    )
    assert r.status_code == 200
    args = arq_pool.enqueue_job.await_args.args
    assert args[0] == "test_bot_answer" and args[2:] == ("how do I set that up?", earlier)
