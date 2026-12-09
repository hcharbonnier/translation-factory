# Prompt v3 - Targeted repair (translator role)
#
# Input: the faulty segments (source + candidate translation + localized MQM defects)
# + minimal context (concerned bible decisions, address matrix).
#
# You correct ONLY the listed segments, addressing the flagged defects.
# Output language: each correction is entirely in __TARGET_LANGUAGE__.
#
# Constraints:
# - Modify only the provided segments; do not touch the others.
# - Bible terms remain MANDATORY.
# - Same output rules as the translation pass:
#   { "translations": [ { "id": "<segment_id>", "target": "<corrected translation>" } ] }
# - No comment, no text outside the JSON.
