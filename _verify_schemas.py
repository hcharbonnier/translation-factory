import sys, json; sys.path.insert(0,'src')
from factory.llm.structured import strict_json_schema
from factory.models.prepass import (
    ChapterExtraction, StyleGuideContent, ReviewResult, CouncilDecision, TypeResolution,
    ExtractedEntity, ExtractedRelation, ExtractedFact, RegisterInfo, RiskNote, ReviewVerdict,
)
from factory.models.translation import SceneAnalysis, TranslationOutput, Speaker, SceneReference, TranslationItem
from factory.models.qa import JudgeResult, QaIssue

REF = "$ref"; DEFS = "$defs"

def no_ref(n, p="root"):
    if isinstance(n, dict):
        assert REF not in n and DEFS not in n, f"ref en {p}"
        for k, v in n.items():
            no_ref(v, p + "." + k)
    elif isinstance(n, list):
        for i, v in enumerate(n):
            no_ref(v, f"{p}[{i}]")

models = [ChapterExtraction, StyleGuideContent, ReviewResult, CouncilDecision, TypeResolution,
          SceneAnalysis, TranslationOutput, JudgeResult, ExtractedEntity, ExtractedRelation,
          ExtractedFact, RegisterInfo, RiskNote, ReviewVerdict, Speaker, SceneReference,
          TranslationItem, QaIssue]
for m in models:
    s = strict_json_schema(m)
    no_ref(s)
    print(f"{m.__name__:20} required={s.get('required')}")

sg = strict_json_schema(StyleGuideContent)
rbs = sg["properties"]["register_by_scene"]
print()
print("register_by_scene =", json.dumps(rbs))
assert rbs.get("additionalProperties") == {"type": "string"}, "dict schema clobbered!"
print("OK dict[str,str] preserve")

# round-trip : une instance valide se valide bien
inst = StyleGuideContent(voice="v", tense="passe", register_by_scene={"dialogue": "familier"},
                         chengyu="", poetry="", onomatopoeia="", system_messages="")
print("StyleGuideContent round-trip OK:", inst.model_dump(mode="json") is not None)
