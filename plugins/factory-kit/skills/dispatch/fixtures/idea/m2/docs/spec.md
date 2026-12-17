# Spec

## Milestone m1: counts the words of a file

`python3 -m tally FILE` prints the number of words in FILE and exits 0.

- A word is a run of characters without whitespace; any run of spaces, tabs or newlines separates two words.
- An empty file prints 0.

## Milestone m2: counts lines with --lines

`python3 -m tally --lines FILE` prints the number of lines in FILE and exits 0.

- A line ends with a newline; a last line without one still counts.
- Without `--lines` the tool counts words as before.
