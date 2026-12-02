# Output guidance example 1

One team's Output guidance (`output-guidance.txt`, verbatim) and two releases they
published by hand, trimmed for the repository from `_reference/example-instructions/ex1`
(which is gitignored):

- at most three public notes and one internal note per product;
- review processing instructions and `<draft-comment>`s removed (they carry reviewers'
  addresses), and Heretto's `class` attributes stripped;
- the Jira host replaced with `jira.example`.

`describe-it-template.dita` is the template "Describe it" should turn the guidance into.
It places the Cloud Publishing introduction *after* its heading, as both published releases
do; the guidance says *before*.

Used by `tests/unit/services/test_reference_output.py` (assembly reproduces the published
topics) and `tests/integration/test_reference_output_live.py` (opt-in: a real model, given
the guidance, produces the house style).
