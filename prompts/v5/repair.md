# Prompt v4 - Targeted repair (translator role)
#
# Input: the same frame as the translation pass - stable prefix (instructions
# + style guide + bible core), arc block, present entities (decisions
# + address matrix), continuity (previous chapter summary + last
# translated lines) - then the segments to process (source + candidate translation
# + localized MQM defects if any) with their direct neighbors.
#
# You process ONLY the listed segments, according to the goal requested by the
# instruction (correct the flagged defects, or reword at equal fidelity),
# respecting the style, the register and the consistency with the neighbors.
# Output language: each produced segment is entirely in __TARGET_LANGUAGE__.
#
# Constraints:
# - Modify only the provided segments; do not touch the others.
__POLITENESS_RULES__
__TRANSLATE_CONSTRAINTS__
# - Output: one object per processed segment, no other.
