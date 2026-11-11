from zoneinfo import ZoneInfo

import pytest
from mcp import Client
from sqlalchemy import select

from athena.connector.server import build_server
from athena.db.models import ExamTask, ExamTaskLink, File
from athena.exams import exam_key, is_exam, rebuild_exam_index, split_tasks
from athena.extract import extract_pending
from athena.indexer import index_files
from athena.semester import Semester
from athena.sync import sync_semesters


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("ws25/os/Altklausuren/Klausur_WS2023.pdf", True),
        ("ws25/os/Probeklausur.pdf", True),
        ("ws25/os/exam_2022_solution.pdf", True),
        ("ws25/os/Nachklausur SS24.pdf", True),
        ("ws25/os/Vorlesung/03_Scheduling.pdf", False),
        ("ws25/os/Examples/demo.pdf", False),  # "exam" inside a word
        ("ws25/os/Submission/Klausur_Vorbereitung.pdf", False),  # own upload
    ],
)
def test_is_exam(path, expected):
    assert is_exam(path) is expected


def test_exam_key_pairs_exams_and_solutions():
    assert exam_key("os/Altklausuren/Klausur_WS2023.pdf") == exam_key(
        "os/Altklausuren/Klausur_WS2023_Loesung.pdf"
    )
    assert exam_key("os/Klausur-2022.pdf") == exam_key("os/Klausur 2022 mit Lösungen.pdf")
    assert exam_key("os/Klausur_WS2023.pdf") != exam_key("os/Klausur_WS2022.pdf")


def test_split_tasks():
    pages = [
        "Klausur Betriebssysteme WS23\nName: ____\nAufgabe 1 (10 Punkte): Prozesse\n"
        "Erklären Sie den Unterschied zwischen Prozess und Thread.\n"
        "Aufgabe 2: Scheduling\nGegeben sind drei Prozesse. Wenden Sie Round Robin an.",
        "Hinweis: siehe Aufgabe 1.\nAufgabe 2.1 bleibt hier\nAufgabe 3 [12 P] Paging\n"
        "Wie viele Seitentabelleneinträge braucht man? Erklären Sie den TLB.",
        "Aufgabe 3 Fortsetzung ohne neue Nummer\nAufgabe 4\nDeadlocks: Coffman-Bedingungen",
    ]
    tasks = split_tasks(pages)
    assert [(t.number, t.title, t.first_page, t.last_page) for t in tasks] == [
        (1, "Prozesse", 1, 1),
        (2, "Scheduling", 1, 2),
        (3, "Paging", 2, 3),
        (4, "", 3, 3),
    ]
    assert "Round Robin" in tasks[1].text and "TLB" in tasks[2].text
    assert split_tasks(["Kein Aufgabenformat hier"]) == []
    assert split_tasks(["Aufgabe 7: mitten drin"]) == []  # exams start at 1-3


async def test_exam_index_links_tasks_to_lectures(sessions, tmp_path, pdf):
    sem = Semester.model_validate(
        {
            "id": "ws25",
            "label": "WS25/26",
            "start": "2025-10-13",
            "end": "2026-02-13",
            "modules": [{"id": "os", "name": "Betriebssysteme"}, {"id": "la", "name": "LA"}],
        }
    )
    os_dir = tmp_path / "ws25" / "os"
    (os_dir / "Altklausuren").mkdir(parents=True)
    (os_dir / "Vorlesung").mkdir()
    (os_dir / "Vorlesung" / "VL02_Scheduling.pdf").write_bytes(
        pdf(
            [
                "Betriebssysteme\nScheduling\nÜberblick",
                "Betriebssysteme\nRound Robin\nRound Robin verteilt Zeitscheiben fair. "
                "Round Robin Scheduling mit Quantum.",
            ]
        )
    )
    (os_dir / "Vorlesung" / "VL05_Speicher.pdf").write_bytes(
        pdf(
            [
                "Betriebssysteme\nSpeicherverwaltung\nÜberblick",
                "Betriebssysteme\nPaging\nSeitentabellen und der TLB übersetzen Adressen.",
            ]
        )
    )
    exam = [
        "Klausur WS23\nAufgabe 1: Scheduling\nWenden Sie Round Robin Scheduling mit "
        "Zeitscheiben an. Round Robin Quantum 2.",
        "Aufgabe 2: Speicher\nErklären Sie Seitentabellen und den TLB.",
    ]
    (os_dir / "Altklausuren" / "Klausur_WS23.pdf").write_bytes(pdf(exam))
    (os_dir / "Altklausuren" / "Klausur_WS23_Loesung.pdf").write_bytes(
        pdf(["Lösung\nAufgabe 1: Round Robin ...", "Aufgabe 2: Seitentabelle ..."])
    )
    la_dir = tmp_path / "ws25" / "la"
    la_dir.mkdir(parents=True)
    (la_dir / "VL01.pdf").write_bytes(pdf(["Round Robin hat hier nichts zu suchen"]))

    async with sessions() as session:
        await sync_semesters(session, [sem], ZoneInfo("Europe/Berlin"))
        await index_files(session, tmp_path)
        await extract_pending(session, tmp_path)
        report = await rebuild_exam_index(session)
        assert (report.exams, report.tasks) == (1, 2)

        tasks = (await session.scalars(select(ExamTask).order_by(ExamTask.number))).all()
        paths = dict((await session.execute(select(File.id, File.path))).all())
        assert [(t.number, t.title) for t in tasks] == [(1, "Scheduling"), (2, "Speicher")]
        assert paths[tasks[0].solution_file_id].endswith("Klausur_WS23_Loesung.pdf")
        assert (tasks[1].solution_first_page, tasks[1].solution_last_page) == (2, 2)

        links = (
            await session.scalars(
                select(ExamTaskLink).order_by(ExamTaskLink.task_id, ExamTaskLink.rank)
            )
        ).all()
        first = {link.task_id: link for link in links if link.rank == 1}
        assert paths[first[tasks[0].id].file_id].endswith("VL02_Scheduling.pdf")
        assert first[tasks[0].id].page == 2
        assert paths[first[tasks[1].id].file_id].endswith("VL05_Speicher.pdf")
        # never links to exams, solutions or other modules
        linked = {paths[link.file_id] for link in links}
        assert not any("Altklausuren" in p or "/la/" in p for p in linked)

        again = await rebuild_exam_index(session)  # rebuild replaces, doesn't duplicate
        assert again.tasks == 2
        assert len((await session.scalars(select(ExamTask))).all()) == 2
        lecture_id = first[tasks[1].id].file_id

    async with Client(build_server(sessions)) as client:
        found = (
            await client.call_tool("exam_tasks", {"module": "os", "topic": "TLB"})
        ).structured_content["result"]
        assert [(t["number"], t["title"]) for t in found] == [(2, "Speicher")]
        assert found[0]["related"][0]["path"].endswith("VL05_Speicher.pdf")
        assert found[0]["related"][0]["chapter"] == "Paging"
        assert found[0]["solution_pages"] == [2, 2]

        all_tasks = (await client.call_tool("exam_tasks", {"module": "os"})).structured_content
        assert len(all_tasks["result"]) == 2

        for_lecture = (
            await client.call_tool("exam_tasks_for_lecture", {"file_id": lecture_id})
        ).structured_content["result"]
        assert [t["number"] for t in for_lecture] == [2]

        assert (await client.call_tool("exam_tasks", {"module": "xyz"})).is_error
        assert (await client.call_tool("exam_tasks_for_lecture", {"file_id": 999999})).is_error
