# tally

## Goal
A small command line tool that counts the words and the lines of a text file.

## Users
One developer who wants a quick count from a terminal.

## Non-goals
No web page, no packaging, no other file formats than plain text.

## Kill criteria
Stop if the word count cannot be made to match the standard definition of a word: any run of whitespace separates two words.

## Milestones
1. Counts the words of a file.
2. Counts lines with --lines.

## Stack
Python standard library only. No packages, no services, nothing that costs money or needs credentials.

```json charter
{"version": 1, "slug": "tally", "stack": ["python"], "milestones": ["Counts the words of a file", "Counts lines with --lines"]}
```
