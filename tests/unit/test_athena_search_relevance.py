"""Search relevance set from the local test report (2026-11-10).

Each test is one query that ranked badly on the real material. The corpus mimics the
situation: pages are inserted directly, so long documents cost nothing.
"""

import hashlib
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from athena.db.models import DocumentPage, File, Item, ItemKind, Module, Source
from athena.search import fold, score, search, sheet_reference
from athena.semester import Semester
from athena.sync import sync_semesters

FORK_PAPER = (
    "The fork() system call: fork duplicates the process. Fork is no longer simple; "
    "fork encourages bad abstractions, fork is slow, fork does not compose. Fork."
)
PAGING = (
    "Each page table entry maps a virtual page to a physical frame. A page table walk "
    "reads the page table hierarchy; the page table base register points to the root "
    "page table. Page table entries carry present and dirty bits."
)
SCHEDULING = "Process scheduling: round robin, priorities and the process scheduling queue"


async def corpus(session) -> None:
    sem = Semester.model_validate(
        {
            "id": "ws25",
            "label": "WS25/26",
            "start": "2025-10-13",
            "end": "2025-10-14",
            "modules": [
                {"id": "os", "name": "Betriebssysteme"},
                {"id": "dt", "name": "Digitaltechnik"},
            ],
        }
    )
    await sync_semesters(session, [sem], ZoneInfo("Europe/Berlin"))
    modules = {m.key: m for m in (await session.scalars(select(Module))).all()}

    async def add(path: str, pages: dict[int, str], page_count: int, sheet: int | None = None):
        module = modules[path.split("/")[1]]
        content = "\n".join(pages.values())
        item_id = None
        if sheet is not None:
            item = await session.scalar(
                select(Item).where(Item.module_id == module.id, Item.number == sheet)
            )
            if item is None:
                item = Item(
                    module_id=module.id,
                    kind=ItemKind.EXERCISE_SHEET,
                    number=sheet,
                    source=Source.CRAWLER,
                )
                session.add(item)
                await session.flush()
            item_id = item.id
        digest = hashlib.sha256(content.encode()).hexdigest()
        file = File(
            module_id=module.id,
            item_id=item_id,
            path=path,
            sha256=digest,
            size_bytes=len(content),
            page_count=page_count,
            text_sha256=digest,
        )
        session.add(file)
        await session.flush()
        session.add_all(DocumentPage(file_id=file.id, page=p, text=t) for p, t in pages.items())

    # fork: a paper in "Related Work" that says "fork" on every page, and the lecture.
    await add(
        "ws25/os/Material/Related Work/A fork() in the road.pdf",
        {p: f"Section {p}. {FORK_PAPER}" for p in range(1, 13)},
        12,
    )
    await add(
        "ws25/os/Vorlesung/02_Process.pdf",
        {1: "Processes", 14: "Creating processes: fork() creates a child process."},
        30,
    )
    await add(
        "ws25/os/Vorlesung/Code/02_5_fork.c",
        {1: "#include <unistd.h>\nint main(void) { pid_t pid = fork(); return 0; }"},
        1,
    )
    # page table: the Intel SDM (1,772 pages) talks about page tables a lot.
    await add(
        "ws25/os/Material/Intel SDM.pdf",
        {p: f"4.{p} Paging. {PAGING} {PAGING}" for p in range(2900, 2910)},
        1772,
    )
    await add(
        "ws25/os/Vorlesung/04_Paging.pdf",
        {7: "Page table: maps virtual to physical addresses. Multi-level page table."},
        40,
    )
    # process scheduling: the same deck twice.
    for name in ("03_Scheduling.pdf", "03_1_Scheduling.pdf"):
        await add(f"ws25/os/Vorlesung/{name}", {5: SCHEDULING, 6: name}, 20)
    # Prozesse: one slide with four animation steps.
    steps = ["Prozesse", "Prozesse: Zustände", "Prozesse: Zustände, Übergänge", "Prozesse: alles"]
    await add(
        "ws25/os/Vorlesung/02_Prozesse.pdf",
        {5 + i: step for i, step in enumerate(steps)} | {20: "Threads und Prozesse"},
        30,
    )
    # KV-Diagramm: one sheet in two folders.
    for folder in ("Übungsblätter", "Übungsblatt 07"):
        await add(
            f"ws25/dt/Übung/{folder}/blatt07.pdf",
            {1: "Aufgabe 1: Vereinfachen Sie mit einem KV-Diagramm."},
            2,
            sheet=7,
        )
    # Übungsblatt 2: the OS sheet is called "Assignment 2".
    await add(
        "ws25/os/Assignments/Assignment 2/Assignment 2.pdf",
        {1: "Assignment 2: Implement the fork system call in OS/161.", 2: "Submission rules"},
        2,
        sheet=2,
    )
    await session.commit()


@pytest.fixture
async def indexed(session):
    await corpus(session)
    return session


async def test_fork_finds_the_lecture_before_the_paper(indexed):
    hits = await search(indexed, "fork", limit=5)
    paths = [h.path for h in hits]
    assert "ws25/os/Vorlesung/02_Process.pdf" in paths
    assert "ws25/os/Vorlesung/Code/02_5_fork.c" in paths
    paper = [h for h in hits if "Related Work" in h.path]
    assert len(paper) <= 2
    assert not hits[0].path.endswith("A fork() in the road.pdf")


async def test_page_table_prefers_slides_over_long_manuals(indexed):
    hits = await search(indexed, "page table")
    assert hits[0].path == "ws25/os/Vorlesung/04_Paging.pdf"
    manual = [h for h in hits if h.path.endswith("Intel SDM.pdf")]
    assert len(manual) <= 2  # the remaining pages are folded into its hits
    assert sum(len(h.other_pages) for h in manual) + len(manual) == 10


async def test_identical_slide_decks_appear_once(indexed):
    hits = await search(indexed, "process scheduling")
    decks = [h for h in hits if h.path.endswith("Scheduling.pdf") and h.page == 5]
    assert len(decks) == 1


async def test_animation_steps_are_one_hit(indexed):
    hits = await search(indexed, "Prozesse", module="os")
    assert [(h.path, h.page) for h in hits][:2] == [
        ("ws25/os/Vorlesung/02_Prozesse.pdf", 5),
        ("ws25/os/Vorlesung/02_Prozesse.pdf", 20),
    ]
    assert hits[0].other_pages == (6, 7, 8)
    assert len(hits) == 2


async def test_same_file_in_two_folders_appears_once(indexed):
    hits = await search(indexed, "KV-Diagramm")
    assert [h.path.rsplit("/", 1)[-1] for h in hits] == ["blatt07.pdf"]


@pytest.mark.parametrize(
    "query", ["Übungsblatt 2", "Blatt 02", "assignment 2", "Übungsblatt Nr. 2", "Sheet 2"]
)
async def test_sheet_number_finds_the_sheet_whatever_its_name(indexed, query):
    hits = await search(indexed, query, module="os")
    assert [(h.path, h.page) for h in hits] == [
        ("ws25/os/Assignments/Assignment 2/Assignment 2.pdf", 1)
    ]
    assert hits[0].snippet.startswith("Assignment 2: Implement")


async def test_sheet_number_with_terms_searches_inside_the_sheet(indexed):
    (hit,) = await search(indexed, "Blatt 2 Submission", module="os")
    assert (hit.path, hit.page) == ("ws25/os/Assignments/Assignment 2/Assignment 2.pdf", 2)
    assert "**Submission**" in hit.snippet
    # Terms not on the sheet: the sheet itself is still the answer.
    (hit,) = await search(indexed, "Blatt 2 Deadlock", module="os")
    assert hit.page == 1


async def test_unknown_sheet_falls_back_to_full_text(indexed):
    assert await search(indexed, "Blatt 9", module="os") == []
    hits = await search(indexed, "Übungsblatt 7 KV-Diagramm")
    assert [h.path.rsplit("/", 1)[-1] for h in hits] == ["blatt07.pdf"]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Übungsblatt 2", (2, "")),
        ("blatt 03 deadlock", (3, "deadlock")),
        ("Assignment 2 fork", (2, "fork")),
        ("page table", None),
        ("Blatt 2025", None),
        ("Merkblatt 2", None),
    ],
)
def test_sheet_reference(query, expected):
    assert sheet_reference(query) == expected


def test_score_saturates_and_ranks_down_long_documents_and_background_folders():
    plain = score(1.0, "ws25/os/VL/01.pdf", 40)
    assert plain == pytest.approx(2 / 3)
    assert score(1.0, "ws25/os/VL/01.pdf", None) == plain
    assert score(0.1, "x/a.pdf", 1) < score(0.2, "x/a.pdf", 1) < score(2.0, "x/a.pdf", 1) < 1
    assert score(20.0, "x/a.pdf", 1) / score(2.0, "x/a.pdf", 1) < 1.25  # saturation
    assert score(1.0, "ws25/os/Material/manual.pdf", 1772) < 0.15 * plain
    assert score(1.0, "ws25/os/Related Work/paper.pdf", 10) == pytest.approx(0.3 * plain)
    assert score(1.0, "ws25/os/Literatur/buch.pdf", 10) == pytest.approx(0.3 * plain)
    assert score(1.0, "ws25/os/Related Work.pdf", 10) == plain  # only folders count


def test_fold_without_candidates():
    assert fold([], limit=5, per_file=2) == []
