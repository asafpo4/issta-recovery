"""Shows which law sections RAGFlow returns for each case situation (infra/README.md, block 24.1).

    cd services/agent-service
    .venv/bin/python -m scripts.check_rag

It reads the service's own .env and uses the service's own retriever, situations and search words, so it shows
what a real job would get. It prints section ids only: never a passage, the key, the address or the dataset id.
An error is shown by its class name alone, with no traceback, because an error text can hold the address.
Exit 0 only when every situation got at least one section.
"""

import sys
from itertools import product
from typing import get_args

from app.config import load_settings
from app.job_graph import search_query
from app.law import Situation
from app.rag import MAX_PASSAGES, LawRetriever, get_retriever


def all_situations() -> list[Situation]:
    """Every Situation there can be (8). The values come from the type itself, so a new leg is not missed here."""
    legs = get_args(Situation.__annotations__["leg"])
    return [Situation(leg, alternatives, owed) for leg, alternatives, owed in product(legs, (True, False), (True, False))]


def check(retriever: LawRetriever) -> list[tuple[Situation, list[str]]]:
    """(situation, section ids) for every situation, searched as the job graph does. A search error is raised."""
    return [
        (situation, [passage.section_id for passage in retriever.search(search_query(situation), MAX_PASSAGES)])
        for situation in all_situations()
    ]


def line(situation: Situation, sections: list[str]) -> str:
    yes_no = {True: "yes", False: "no"}
    return (
        f"leg={situation.leg} alternatives={yes_no[situation.has_alternatives]} "
        f"compensation={yes_no[situation.compensation_owed]}: {', '.join(sections) or '(no section)'}"
    )


def main() -> int:
    try:
        settings = load_settings()  # a bad .env ends here with the service's own message, which names no value
        if settings.ragflow_url is None:
            print("check_rag: RAGFlow is not configured (RAGFLOW_URL is not set)", file=sys.stderr)
            return 1
        found = check(get_retriever(settings))
    except Exception as exc:  # the class name only: never the message or a traceback
        print(f"check_rag: the search failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    for situation, sections in found:
        print(line(situation, sections))
    return 0 if all(sections for _, sections in found) else 1


if __name__ == "__main__":
    sys.exit(main())
