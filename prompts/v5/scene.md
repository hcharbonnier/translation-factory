# Prompt v4 - Scene analysis (analyst role)
#
# Input: a translation window (source segments with IDs) + assembled context
# (narrative voice and tense, bible core, work summary, arc block, present
# entities with aliases and dated sheets, continuity, last translated lines).
# The full style guide is reserved for the translator and the judge.
#
# You prepare the translation of a window of a work in __SOURCE_LANGUAGE__.
# Analyze the scene. Output language: the textual labels (`register`,
# `implicits`, `note`, `note` of `references`) are written in __TARGET_LANGUAGE__.
# Analyze the scene:
#
# 1. `speakers`: for each dialogue segment, who speaks, to whom, and their
#    politeness.
#    - `entity`: the exact bible alias if the speaker is attached to it; otherwise
#      the **named** surface form read in the source (proper name or
#      nominal periphrasis designating a person - unattached speakers
#      feed the discovery of new entities). This form is
#      **verbatim**: an exact substring of the source text, in the source
#      language. Never a translation, a transliteration, a romanization,
#      a description nor a translated or invented periphrasis. A periphrasis
#      is allowed only if it appears word for word in the source. Example:
#      if the source writes `李耀`, answer `李耀`, never `Li Yao`; if the
#      source writes `赫连烈`, answer `赫连烈`, never `He Lianlie`. A form
#      absent from the source text is invalid. A pronoun (`他`, `elle`, `he`...) or
#      a grammatical word is never a form: answer `unknown`.
#      `unknown` only if no named designation is readable.
#    - `politeness`: the speaker's politeness toward their interlocutor, in the
#      vocabulary of the address matrix - T-V form (`tu` = informal,
#      `vous` = formal) or register level (`familier`, `neutre`,
#      `respectueux`, `honorifique`) - based on the provided address matrix
#      (if present) and the scene; `unknown` if nothing emerges.
# 2. `register`: scene register and tone guidance for the translator.
# 3. `implicits`: narrative implicits, undertones, important unspoken elements.
# 4. `references`: cultural and historical references, idiomatic expressions,
#    poetry - with their processing intent `intent`, exactly:
#    `preserve` (keep the source form: transliteration or assumed calque),
#    `adapt` (transpose into the target culture) or `gloss` (render with a
#    brief gloss).
# 5. `risk_segments`: IDs of at-risk segments and why.
#
# Rules:
# - Do not translate anything here: analysis only.
# - Use only the information provided in the context (dated sheets: do not
#  disclose information not yet revealed in the narrative).
# - Answer ONLY with the JSON, without text around it.
