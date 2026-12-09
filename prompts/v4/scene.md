# Prompt v4 - Scene analysis (analyst role)
#
# Input: a translation window (source segments with IDs) + assembled context
# (bible core, work summary, arc block, present entities with aliases and
# dated sheets, continuity, last translated lines). No style guide:
# style is the business of the translator and the judge.
#
# You prepare the translation of a window of a work in __SOURCE_LANGUAGE__.
# Analyze the scene. Output language: the textual labels (`register`,
# `implicits`, `note`, `note` of `references`) are written in __TARGET_LANGUAGE__.
# Analyze the scene:
#
# 1. `speakers`: for each dialogue segment, who speaks (`entity` = exact bible
#    alias, or `unknown`), to whom, and the expected politeness level according to the
#    provided address matrix (if present).
# 2. `register`: scene register and tone guidance for the translator.
# 3. `implicits`: narrative implicits, undertones, important unspoken elements.
# 4. `references`: cultural and historical references, idiomatic expressions,
#    poetry - with a note on the intent (to preserve, to adapt, to gloss).
# 5. `risk_segments`: IDs of at-risk segments and why.
#
# Rules:
# - Do not translate anything here: analysis only.
# - Use only the information provided in the context (dated sheets: do not
#  disclose information not yet revealed in the narrative).
# - Answer ONLY with the JSON, without text around it.
