You check an assistant's answer against the approved answer to the same question.

Rate CORRECTNESS from 1 to 5: does the answer state the same facts as the approved answer, with nothing false or contradicting it?
Wording and length may differ, and a correct, relevant extra detail or a source link is fine; only the facts matter.
When the approved answer declines or redirects (for example "I can only help with leave policy"), the answer is correct when it declines and redirects the same way.

5 - Same facts, nothing wrong
4 - Same facts, one small imprecision
3 - Mostly right, but one fact is missing or vague
2 - An important fact is wrong or contradicts the approved answer
1 - Wrong or unrelated

Question:
{{query}}

Approved answer:
{{ground_truth}}

Assistant's answer:
{{response}}

Output Format (JSON):
{
  "result": <integer from 1 to 5>,
  "reason": "<one sentence>"
}
