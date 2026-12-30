---
name: pr
description: Use when writing, opening, or updating a pull request body or PR description, including filling a repository's pull request template.
metadata:
  credits:
    skill: show-me
    author: Dex Horthy
    organisation: Humanlayer
    url: "https://github.com/humanlayer/skills/blob/main/plugins/show-me/skills/show-me/SKILL.md"
---

# PR

Write a pull request body that says why the change exists, shows what changed, proves it works, and states the risk of merging it.

This skill is provider-agnostic. It works with any code host and any assistant that can read a diff.

Use this template for the PR body:

```markdown
## Intent

**Why:** <the problem or goal behind the change, in one or two sentences>
**User impact:** <what changes for the people who use the product, or "None (internal change)">
**Out of scope:** <what this PR deliberately does not do, or "Nothing noted">
**Task:** <issue, ticket, or task link, or "None given">

## Summary

<diagram, diff-sketch, or tree>

## Evidence

- **Before:** <screenshot/output/failing test run>
  **After:** <screenshot/output/passing test run>

## Merge Danger

**Door:** <one-way or two-way>

<optional: description>

**Blast Radius:** <one-word description>

<optional: potential ramifications of merge>
```

## Repository Templates

Before writing, look for a pull request template in the target repository (`.github/pull_request_template.md`, `.github/PULL_REQUEST_TEMPLATE.md`, `.github/PULL_REQUEST_TEMPLATE/`, `docs/pull_request_template.md`, or `pull_request_template.md` at the root).

If one exists:

- Fill the template's own sections, in its order, and keep its checklists.
- Put `## Intent` first, above the template's sections, with the heading exactly as written. If the template has its own motivation or context section, still fill it; it may point to the Intent instead of repeating it.
- Add Summary, Evidence, and Merge Danger only where the template has no equivalent section.

## Sections

Skip all preambles and keep prose brief. Use the user's domain language from `GLOSSARY.md` when the repository has one.

### Intent

Automated reviewers read this section to decide whether the change does what it was meant to do. A PR without it may be sent to a human for review only because the intent is missing, so always include it, with the heading exactly `## Intent`.

Write it from the original request: the user's message, the issue, the ticket, or the task description. Never infer the intent from the diff. The diff shows what the code does; the intent says what it was supposed to do, and a reviewer compares the two. An intent copied from the diff makes that comparison useless.

- **Why:** the problem or goal, in the requester's terms.
- **User impact:** what changes for the people who use the product. Say "None (internal change)" for refactors, tooling, and tests.
- **Out of scope:** what the request leaves out, or what you chose not to do. Say "Nothing noted" when nothing applies.
- **Task:** the issue, ticket, or task link. Say "None given" when there is none. Never invent a link or an ID.

When you do not know the original request (no issue, no task, no instruction that explains why), ask the user before writing the body: "What is this change for, and is there a task or issue to link?" If the user does not answer, or you cannot ask, write the section like this and continue with the rest of the body:

```markdown
## Intent

**Why:** Unknown. The original request was not available when this PR was written.
**User impact:** Unknown.
**Out of scope:** Unknown.
**Task:** None given.
```

Do not guess, and do not fill the gaps from commit messages or the diff.

Keep the section short: four lines, one or two sentences each.

### Summary

Pick the smallest view that makes the key point clear.

- Show logic or an algorithm as pseudocode:

```text
on(save)
  if content is unchanged
    return cached result
  write new content
  return fresh result
```

- Show runtime control flow as a call tree:

```text
submitForm
  createSession
    persistPrompt
    launchAgent
  navigateToSession
```

- Show UI structure as a component tree, including state and module boundaries that matter:

```text
<SessionPage> (apps/example/src/routes/session.tsx)
  useSessionEvents()
  <SessionToolbar>
    <RunSkillButton> (packages/ui)
```

- Show file responsibility or a broad refactor as a shallow file tree:

```text
src/
├── commands/       # parses user actions
├── sessions/       # owns session state
└── transport/      # sends API requests
```

- Show component interaction, control flow, or data flow with Mermaid:

```mermaid
sequenceDiagram
    participant User
    participant UI
    participant Daemon
    User->>UI: choose command
    UI->>Daemon: send expanded prompt
    Daemon-->>UI: stream result
```

- Use `diff` when the point is what changes and the surrounding shape already exists. Match the diff shape to the topic.

For a component change:

```diff
 <SessionPage>
   useSessionEvents()
   <SessionToolbar>
+    <RunSkillButton />
   <SessionTimeline>
+    <SkillResultCard />
```

For a file-layout change:

```diff
 src/
 ├── commands/
+│   └── show-me.ts       # expands the slash command
 ├── sessions/
-└── transport.ts
+└── transport/
+    ├── client.ts
+    └── stream.ts
```

For a call-tree or call-stack change:

```diff
 submitForm
   createSession
     persistPrompt
+    expandSkillMention
     launchAgent
-  navigateToSession
+  navigateToSession
+    subscribeToEvents
```

For a state or control-flow change:

```diff
 on(save)
-  write content
+  if content is unchanged
+    return cached result
+  write new content
+  invalidate cache
```

- Show the whole block when most of it is new, when omitted context would hide ownership or order, or when the user needs a copyable target shape:

```ts
function expandSkill(command: string): string {
  const skillName = command.slice(1);
  return `use the ${skillName} skill`;
}
```

#### Guidance

Place each visual next to the short text it supports. Keep only the calls, files, props, states, and boundaries needed to answer the user's current question or the options to resolve the current discussion point.

You may use one of these, you may use several, it is unlikely you will use all of them. Use your judgement and don't overwhelm the user.

### Evidence

Concrete evidence that the change works. Show a before and after.

Screenshots are S-tier - when the environment is set up for it and the change is visual.

Execution-based evidence is A-tier. Test results, console output. Show the exact test that now fails and passes, using pseudocode.

### Merge Danger

Describe whether it's a one-way or two-way door. You can walk back through two-way doors, but not one-way doors. A PR that is cheap to roll back is lower risk. Changes that involve destructive actions or hard-to-reverse decisions are one-way doors.

The blast radius is the potential impact or scope of the changes introduced by this PR. Consider all possibilities. Examples are layout shift, breakages for consumers, mobile responsiveness, etc.
