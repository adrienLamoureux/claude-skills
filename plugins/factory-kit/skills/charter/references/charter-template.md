# <product name>

## Goal
One or two sentences: what the product does and for whom it is done.

## Users
Who uses it, and how (command line, browser, API).

## Non-goals
- What this product will not do.

## Kill criteria
- When to stop: the conditions under which the idea is not worth finishing.

## Hosting and design
- Runs: only on this machine, or hosted at <where>.
- Hosted parts: serverless or pay-as-you-go first; cost per use <amount>, fixed monthly cost <amount>. AWS CDK is only synthesised.
- Settings: one config module reads the environment; .env.example lists every variable.
- React: Atomic Design under <components folder>.

## Milestones
1. First outcome a user can see or run.
2. Second outcome.

## Stack
python, node (list the keys from the charter block).

Needs that cost money or need credentials: none (or list each, with the local stand-in used).

```json charter
{"version": 1, "slug": "my-product", "stack": ["python"], "milestones": ["First outcome a user can see or run", "Second outcome"]}
```
