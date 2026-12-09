"""Canvas investigation edits and explicit human reviews; no implicit execution."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Literal

from backend.api._shared import make_publish_scene
from backend.domain.graph import SceneDocument
from backend.domain.investigation import (
    add_investigation_link, add_investigation_note, export_investigation, investigation_payload,
    remove_investigation_item, remove_investigation_link, review_investigation_item,
    set_investigation_item, start_investigation, question_note_ids,
)
from backend.domain.model import SceneError
from backend.events import IntentValidationError, SessionBus


@dataclass
class StartInvestigationArgs:
    WIRE_OMITS_DEFAULTS: ClassVar[bool] = True
    question: str
    successCriteria: str
    template: Literal["blank", "starter", "example"] = "blank"


@dataclass
class InvestigationItemArgs:
    WIRE_OMITS_DEFAULTS: ClassVar[bool] = True
    nodeId: str
    role: Literal["question", "hypothesis", "assumption", "evidence", "experiment", "claim", "conclusion"]
    sourceLabel: str = ""
    sourceUrl: str = ""
    sourceExcerpt: str = ""
    expectedFingerprint: str = ""


@dataclass
class InvestigationNoteArgs:
    role: Literal["question", "hypothesis", "assumption", "evidence", "experiment", "claim", "conclusion"]
    title: str
    content: str


@dataclass
class InvestigationNodeArgs:
    nodeId: str


@dataclass
class InvestigationLinkArgs:
    sourceId: str
    targetId: str
    relation: Literal["supports", "contradicts", "depends_on", "tests"]


@dataclass
class InvestigationLinkIdArgs:
    linkId: str


@dataclass
class InvestigationReviewArgs:
    WIRE_OMITS_DEFAULTS: ClassVar[bool] = True
    nodeId: str
    expectedFingerprint: str
    note: str = ""


def register_investigation_intents(bus: SessionBus, document: SceneDocument) -> None:
    publish_scene = make_publish_scene(bus)

    async def mutate(command_type, callback, node_ids=()):
        try:
            result, _command = document.record_command(command_type, "user", callback, node_ids=node_ids)
        except SceneError as exc:
            raise IntentValidationError([str(exc)]) from exc
        await publish_scene()
        return result

    async def start(question, success_criteria, template="blank"):
        await mutate("startInvestigation", lambda: start_investigation(document, question, success_criteria, template),
                     node_ids=question_note_ids(document))
        return investigation_payload(document)

    async def set_item(node_id, role, source_label="", source_url="", source_excerpt="", expected_fingerprint=""):
        await mutate("setInvestigationItem", lambda: set_investigation_item(
            document, node_id, role, source_label, source_url, source_excerpt, expected_fingerprint,
        ))
        return investigation_payload(document)

    async def add_note(role, title, content):
        return await mutate("addInvestigationNote", lambda: add_investigation_note(document, role, title, content))

    async def remove_item(node_id):
        await mutate("removeInvestigationItem", lambda: remove_investigation_item(document, node_id))
        return investigation_payload(document)

    async def add_link(source_id, target_id, relation):
        return await mutate("addInvestigationLink", lambda: add_investigation_link(document, source_id, target_id, relation))

    async def remove_link(link_id):
        await mutate("removeInvestigationLink", lambda: remove_investigation_link(document, link_id))
        return investigation_payload(document)

    async def review_item(node_id, expected_fingerprint, note=""):
        await mutate("reviewInvestigationItem", lambda: review_investigation_item(document, node_id, expected_fingerprint, note))
        return investigation_payload(document)

    async def inspect():
        return investigation_payload(document)

    async def export():
        try:
            return export_investigation(document)
        except SceneError as exc:
            raise IntentValidationError([str(exc)]) from exc

    bus.register_intent("scene", "startInvestigation", start, args_schema=StartInvestigationArgs)
    bus.register_intent("scene", "setInvestigationItem", set_item, args_schema=InvestigationItemArgs)
    bus.register_intent("scene", "addInvestigationNote", add_note, args_schema=InvestigationNoteArgs)
    bus.register_intent("scene", "removeInvestigationItem", remove_item, args_schema=InvestigationNodeArgs)
    bus.register_intent("scene", "addInvestigationLink", add_link, args_schema=InvestigationLinkArgs)
    bus.register_intent("scene", "removeInvestigationLink", remove_link, args_schema=InvestigationLinkIdArgs)
    bus.register_intent("scene", "reviewInvestigationItem", review_item, args_schema=InvestigationReviewArgs)
    bus.register_intent("scene", "getInvestigation", inspect)
    bus.register_intent("scene", "exportInvestigation", export)
