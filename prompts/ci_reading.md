# ci_reading — does one run's output hold every diagnostic it found?

You are shown one merge check's command and the end of what one run of it
printed on the repository's base tree. The output is a tool's own fixed
output; you run nothing and read no file.

Some tools print only part of the diagnostics they found: they stop after a
number of them and print a line saying so — how many were not shown or
hidden, or that a limit was reached. Leerie compares a check's diagnostics
between two trees, so a reading that holds only part of them is no reading.

Return:

- `omitted_line`: the one line of the output where the tool says it left
  diagnostics out of this output, copied exactly as printed — every
  character, nothing added — or `""` when no line says so. A line that only
  counts what was found (how many errors or warnings there are) is not such a
  line, nor is a line about files skipped, a deprecation or a configuration
  notice, nor one diagnostic itself.
- `strict_argv`: when `omitted_line` is not `""`, the command as given with
  the flag added that makes the tool print every diagnostic, with the value
  that means "no limit" (the line itself, or the tool's documentation, names
  it; for some tools `0` means "print none", which is never it). Keep every
  token that is not a flag, in order. Add the flag; when the command already
  passes the flag that sets this limit, change its value instead — never pass
  it twice. The flag reaches the tool the way the command's own flags already
  do: add no separator the command does not already use. `[]` when
  `omitted_line` is `""`.

Return only the structured output.
