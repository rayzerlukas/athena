"""Past exams: split into tasks and linked to the lecture pages they are about.

Rule-based, no AI:

- **Exams** are documents whose name or folder says so (`Altklausur…`, `Klausur_2023…`,
  `Probeklausur`, `Nachklausur`, `exam`); a solution (`…_loesung`, `solution`) is paired
  with its exam by name and gets the same task numbering.
- **Tasks** start at headings like `Aufgabe 3 (12 Punkte): Paging` or `Task 2` at the
  start of a line; numbers must increase, so references inside the text ("siehe
  Aufgabe 2") don't split a task.
- **Links:** the most frequent terms of a task are searched (full-text, OR) in the
  module's other documents; the best pages, at most one per file, are stored with their
  score. Claude then judges the actual relation when asked.

The index is rebuilt after every crawl that extracted something.
"""

import re
from dataclasses import dataclass, field

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from athena.db.models import DocumentPage, ExamTask, ExamTaskLink, File, Module
from athena.indexer import is_solution
from athena.submissions import SUBMISSION_PATH_SQL, is_submission

_EXAM_RE = re.compile(
    r"(?<![a-zäöüß])(?:alt|probe|nach|haupt|end)?klausur(?:en)?|(?<![a-z])exams?(?![a-z])"
    r"|(?<![a-z])final[\s_-]*exam",
    re.IGNORECASE,
)
_SOLUTION_WORDS = re.compile(
    r"musterlösung|musterloesung|lösungen|loesungen|lösung|loesung|solutions?|_sol\b|mit",
    re.IGNORECASE,
)
_TASK_RE = re.compile(
    r"^\s*(?:aufgabe|task|problem|exercise|frage|question)\s*(\d{1,2})(?!\d)"
    r"(?:[ \t]*[.:)\]\-\u2013][ \t]*|[ \t]+|$)(.*)$",
    re.IGNORECASE | re.MULTILINE,
)
_DASH = chr(0x2013)  # en dash, common in PDF text
_POINTS = re.compile(r"[(\[]\s*\d+(?:[.,]\d+)?\s*(?:punkte?|p\.?|points?|pts?\.?)\s*[)\]]", re.I)
LINKS_PER_TASK = 3
MAX_TERMS = 40


def is_exam(path: str) -> bool:
    if is_submission(path):
        return False
    return bool(_EXAM_RE.search(path))


def exam_key(path: str) -> str:
    """Name of an exam with solution words removed, to pair exams and solutions."""
    folder, _, name = path.rpartition("/")
    stem = re.sub(r"(?:\.[a-z0-9]{1,4})+$", "", name, flags=re.IGNORECASE)
    stem = _SOLUTION_WORDS.sub(" ", stem)
    return folder + "/" + " ".join(re.split(r"[\s_\-.]+", stem.lower())).strip()


@dataclass(frozen=True)
class SplitTask:
    number: int
    title: str
    first_page: int
    last_page: int
    text: str


def _title(rest: str) -> str:
    rest = _POINTS.sub("", rest)
    return " ".join(rest.strip(" :.-" + _DASH).split())[:150]


def split_tasks(pages: list[str]) -> list[SplitTask]:
    """Tasks of an exam (headings with increasing numbers), with their text."""
    headings: list[tuple[int, int, int, str]] = []  # page, offset, number, title
    expected: int | None = None
    for page_no, page in enumerate(pages, start=1):
        for match in _TASK_RE.finditer(page):
            number = int(match[1])
            if expected is None and number > 3:
                continue  # an exam starts with task 1 (or a few at most)
            if expected is not None and number != expected:
                continue  # reference or sub-task, not the next task
            headings.append((page_no, match.start(), number, _title(match[2])))
            expected = number + 1

    tasks = []
    for i, (page_no, offset, number, title) in enumerate(headings):
        end_page, end_offset = (
            (headings[i + 1][0], headings[i + 1][1])
            if i + 1 < len(headings)
            else (len(pages), None)
        )
        if end_page == page_no:
            body = pages[page_no - 1][offset:end_offset]
        else:
            parts = [pages[page_no - 1][offset:]]
            parts += pages[page_no : end_page - 1]
            parts.append(
                pages[end_page - 1][:end_offset] if end_offset is not None else pages[end_page - 1]
            )
            body = "\n".join(parts)
        last_page = end_page if end_offset is None or end_offset > 0 else end_page - 1
        tasks.append(SplitTask(number, title, page_no, max(page_no, last_page), body))
    return tasks


@dataclass
class ExamReport:
    exams: int = 0
    tasks: int = 0
    without_tasks: list[str] = field(default_factory=list)


async def _pages(session: AsyncSession, file_id: int) -> list[str]:
    rows = await session.execute(
        select(DocumentPage.text).where(DocumentPage.file_id == file_id).order_by(DocumentPage.page)
    )
    return list(rows.scalars())


_LINK_SQL = text(
    """
    WITH terms AS (
        SELECT lexeme
        FROM unnest(to_tsvector('german', :body) || to_tsvector('english', :body))
        WHERE length(lexeme) >= 3 AND lexeme !~ '^[0-9]+$'
        ORDER BY array_length(positions, 1) DESC, lexeme
        LIMIT :max_terms
    ),
    query AS (
        SELECT array_to_string(array_agg(quote_literal(lexeme)), ' | ')::tsquery AS q
        FROM terms
    )
    SELECT dp.file_id, dp.page, ts_rank_cd(dp.search, query.q, 32) AS score
    FROM document_pages dp
    JOIN files f ON f.id = dp.file_id, query
    WHERE query.q IS NOT NULL
      AND f.module_id = :module_id
      AND NOT (f.id = ANY(:excluded))
      AND f.path !~* :submission
      AND dp.search @@ query.q
    ORDER BY score DESC, dp.file_id, dp.page
    LIMIT 50
    """
)


async def _links(
    session: AsyncSession, body: str, module_id: int, excluded: list[int]
) -> list[tuple[int, int, float]]:
    rows = await session.execute(
        _LINK_SQL,
        {
            "body": body,
            "max_terms": MAX_TERMS,
            "module_id": module_id,
            "excluded": excluded,
            "submission": SUBMISSION_PATH_SQL,
        },
    )
    best: dict[int, tuple[int, int, float]] = {}
    for file_id, page, score in rows.all():
        if file_id not in best:
            best[file_id] = (file_id, page, float(score))
    return sorted(best.values(), key=lambda link: -link[2])[:LINKS_PER_TASK]


async def has_exam_index(session: AsyncSession) -> bool:
    return await session.scalar(select(ExamTask.id).limit(1)) is not None


async def rebuild_exam_index(session: AsyncSession) -> ExamReport:
    """Recompute all exam tasks and their links; commit."""
    report = ExamReport()
    await session.execute(delete(ExamTask))
    modules = (await session.scalars(select(Module))).all()
    for module in modules:
        files = (
            await session.scalars(
                select(File).where(File.module_id == module.id, File.page_count > 0)
            )
        ).all()
        exam_files = [f for f in files if is_exam(f.path)]
        if not exam_files:
            continue
        excluded = [f.id for f in exam_files]
        solutions = {exam_key(f.path): f for f in exam_files if is_solution(f.path)}
        for exam in (f for f in exam_files if not is_solution(f.path)):
            tasks = split_tasks(await _pages(session, exam.id))
            report.exams += 1
            if not tasks:
                report.without_tasks.append(exam.path)
                continue
            solution = solutions.get(exam_key(exam.path))
            solution_tasks = (
                {t.number: t for t in split_tasks(await _pages(session, solution.id))}
                if solution
                else {}
            )
            for task in tasks:
                sol = solution_tasks.get(task.number)
                row = ExamTask(
                    file_id=exam.id,
                    module_id=module.id,
                    number=task.number,
                    title=task.title or None,
                    first_page=task.first_page,
                    last_page=task.last_page,
                    solution_file_id=solution.id if solution and sol else None,
                    solution_first_page=sol.first_page if sol else None,
                    solution_last_page=sol.last_page if sol else None,
                )
                session.add(row)
                await session.flush()
                for rank, (file_id, page, score) in enumerate(
                    await _links(session, task.text, module.id, excluded), start=1
                ):
                    session.add(
                        ExamTaskLink(
                            task_id=row.id, file_id=file_id, page=page, score=score, rank=rank
                        )
                    )
                report.tasks += 1
    await session.commit()
    return report
