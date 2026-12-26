"""Le schéma envoyé à Gemini est dérivé des mêmes types que la validation locale."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1100)]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Score = Annotated[int, Field(ge=1, le=5)]
Code = Annotated[str, StringConstraints(pattern="^[A-Z]{2}$")]
Domain = Literal["Securite", "Diplomatie", "Commerce/Tech", "Energie", "Climat"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Proof(Strict):
    source_id: Short
    quote: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=12, max_length=240)] | None
    ) = None


class Sourced(Strict):
    evidence: list[Proof] = Field(min_length=1, max_length=4)


class Place(Strict):
    location: Short
    country_code: Code


class World(Sourced, Place):
    title: Short
    analysis: Text
    domain: Domain
    score: Score
    target: Place | None = None


class France(Sourced, Place):
    title: Short
    summary: Text
    category: Literal["importante", "fait_divers"]


class Weekly(Sourced):
    title: Short
    analysis: Text
    domain: Domain
    score: Score


class Conflict(Sourced, Place):
    event: Short
    summary: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2400)]
    type: Literal["international", "intra_national", "insurrection"]
    intensity_rank: Score
    belligerents: str = Field(default="", max_length=220)
    since: str = Field(default="", max_length=24)
    history_ids: list[Short] = Field(default_factory=list, max_length=4)


class GlobalBatch(Strict):
    daily_facts: list[World] = Field(max_length=26)
    weekly_facts: list[Weekly] = Field(max_length=5)


class FrenchBatch(Strict):
    france_facts: list[France] = Field(max_length=16)


class ZoneBatch(Strict):
    conflict_zones: list[Conflict] = Field(max_length=10)


class Decision(Strict):
    id: Short
    supported: bool
    same_as: str = Field(default="", max_length=80)


class Review(Strict):
    decisions: list[Decision] = Field(max_length=60)


SECTIONS = {
    "daily_facts": World,
    "weekly_facts": Weekly,
    "france_facts": France,
    "conflict_zones": Conflict,
}


def schema(cls):
    # La validation complète (tailles, motifs, champs inconnus) reste active en Python.
    raw = cls.model_json_schema()

    def translate(node):
        if isinstance(node, list):
            return [translate(n) for n in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return translate(raw["$defs"][node["$ref"].split("/")[-1]])
        out = {}
        for k, v in node.items():
            if k == "properties":
                out[k] = {name: translate(field) for name, field in v.items()}
            elif k in {
                "type",
                "enum",
                "items",
                "required",
                "anyOf",
                "minimum",
                "maximum",
                "minItems",
                "maxItems",
            }:
                out[k] = translate(v)
        return out

    return translate(raw)
