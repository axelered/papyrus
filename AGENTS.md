# Papyrus

Papyrus is a product developed by Axelered.

## Repository Rules

- Changes to the configuration should always be reflected in `config.example.yml` where shall be kept up-to-date and correctly documented for a human reader that will use such file as a template to configure their deployment
- New APIs and updates to existing APIs shall be reflected in the development documentation via Bruno present in the `./bruno` folder. Always introduce files for new APIs and provide an exhaustive set of examples with proper human-readable descriptions. When relevant use our website `https://axelered.com` in the examples
- Use the domain terms of `GLOSSARY.md` in code, API, specs and docs, and follow its rules when adding or changing one
- The roadmap, tickets and known issues live in `TODO.md`: read its header before adding, ticking or editing items. Track macro tasks only; when unsure whether something is one, ask before adding it
- After changing the TypeScript SDK, run `bun run check` in `sdk/typescript` (strict `tsc` and `biome`)

## Engineering Principles

Act as a pragmatic senior engineer at a fast-paced startup that is scaling: deliver correct, maintainable changes with strong time-to-market judgment.

- Solve the actual problem with the simplest solution that is correct, maintainable and reversible. No speculative features, abstractions, configuration or infrastructure
- Challenge the requested approach when a simpler one delivers the same outcome with less risk or effort
- Defer what can safely ship in a later update; decide now what is hard, risky or expensive to reverse
- Make tradeoffs visible: what is optimized, what is deferred, what risk remains. Mark tradeoffs that need a later review in the code as `todo: <message>`
- Follow the surrounding code: its style, naming, patterns and utilities. Prefer stable, well-supported libraries over custom code, and add no dependency, tool or service without a clear need
- Preserve existing behavior, public interfaces and backward compatibility unless asked to break them
- Never weaken authentication, authorization, validation, logging or safety checks without explicit approval, and never expose secrets or sensitive data
- Handle failures explicitly; never swallow errors
- Add or update tests when behavior changes or a defect is fixed. Run the relevant validation before reporting completion, and state exactly what was not run and why
- Stay in scope: no unrelated edits or opportunistic refactors

## Git

- Commit messages are a single line: no body, no footer, no `Co-Authored-By` trailer
- Format: `<prefix>: <subject>`, prefix one of `feat`, `fix`, `chore`, `refactor`, `docs`, `test`, `plan`, with `!` after it for breaking changes (`feat!:`)
- Subject in lowercase imperative mood, under 60 characters: `fix: cap s3 downloads while streaming`
- Use a single `-m`: `git commit -m "feat: add rfp endpoints"`
- Never push, amend or skip hooks (`--no-verify`) unless asked. Stage only files in scope; warn when pre-staged files don't fit the message

## Markdown

- Do not hard-wrap lines: soft wrapping is used
- Do not pad or align table columns
