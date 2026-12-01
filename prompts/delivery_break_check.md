You check one decision a code change makes against one rule. Another reviewer
listed the decision and said it may break the rule; you were not shown what it
said, and you decide on your own.

Everything you may use is in the message: the RULE, the HUNK (lines the change
added, numbered as they are in the file), the DECISION (the lines that make
the decision) and, for some rules, CITED CODE (code elsewhere that was cited
as already ruling the decision's case out) or a TYPED SOURCE and a WITNESS
(the line cited as holding the decision's fact as a typed value, and the line
cited as letting content into the text the decision reads). You have no
repository, task or discussion to consult, and you need none: answer from the
lines shown.

Return:

- `violates`: true only when the code shown, read on its own, clearly does
  what the RULE describes. False when it does not, when the lines shown do
  not show it, or when they show a deliberate handling the rule does not
  describe. For a case said to be ruled out by CITED CODE: true only when the
  cited code, as shown, really makes the case the decision handles impossible
  where the decision sits; a cited check of another value, another path or a
  different case does not. For a failure carried past: false when the lines
  shown raise the failure, record or report it as a failure, return it to
  their caller as one, or stop; a value a caller can tell from success is not
  hidden. For a fact decided from surface text: true only when the TYPED
  SOURCE, as shown, holds the fact the DECISION matches text for, and the
  WITNESS, as shown, puts content into that same text that the match can
  misread; false when the text's every value is written by code of a fixed
  form (a constant prefix, a format the program alone fills), or when the
  witness feeds some other text.
- `reason`: one sentence naming the lines your answer rests on.

When unsure, answer false: a decision counts against the change only when you
can see the violation in the lines shown.
