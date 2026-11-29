# Probe D: driven cognitive walkthrough

Method sources: the cognitive walkthrough (Wharton, Rieman, Lewis and Polson, 1994), its
streamlined form (Spencer, 2000), and the perception / cognition / action task analysis and
critical-task idea from the FDA human factors guidance (2016) and IEC 62366-1. Rules marked
(glebis) are adapted from glebis `humane:walkthrough` (MIT). Rules marked (mastepanoski) are
adapted from mastepanoski `claude-skills` `cognitive-walkthrough` (MIT).

## Before the walk

1. **Write the task from the person's goal, not from the interface** (glebis). "Get my
   medication list from my hospital into my prep sheet", not "Click Connect, pick Epic".
   A task named with interface nouns leaks the answer to the walker.
2. **Fix the success condition before you start** (glebis). Write the observable end state:
   "the prep sheet lists the 4 medications from the sandbox patient". Do not change it during
   the walk.
3. **Pick the persona** from the repo's `## Personas`. Write down what this person knows and
   does not know: the words they use, the device, the time pressure, what they did before.
4. **Set the mode ceiling** (glebis). Driven: you act in a running app. Prototype: you act in a
   mockup. Static: screenshots only. Code: source only. Your findings can never claim a higher
   mode than the one you actually used. If a step could not be driven, that step's findings
   are hypotheses.

## The walk

**A step is one decision the person makes, not one screen** (glebis). A form with a choice
and a submit is two steps.

At each step, answer these four questions (Wharton et al.), and PERFORM the step before you
answer:

1. Will the person try to achieve the right effect? (Do they form the right goal here?)
2. Will the person notice that the correct action is available?
3. Will the person associate the correct action with the effect they want?
4. If the correct action is performed, will the person see that progress is being made?

Then split the step the FDA way:

- **Perception:** can they see or hear what they need? (contrast, position, off-screen, timing)
- **Cognition:** do they understand it and decide correctly? (words, order, memory load)
- **Action:** can they physically do it? (target size, keyboard, timing, a control that moves)

Record, per step:

| Field | Content |
| --- | --- |
| step | The decision, in the person's words |
| q1-q4 | yes / no, each with the reason |
| pca | Which of perception, cognition, action failed, if any |
| close_call | The persona nearly took the wrong action, then recovered |
| repeated_attempt | The action needed more than one try |
| confirmed_by_acting | `true` only when you performed the step in a driven session |
| evidence | Screenshot path, report excerpt |

**Rules during the walk:**

- **Do not fix as you go** (glebis). Record the problem and continue as the persona would.
  If the persona would be stuck, record a blocker and use the cheapest workaround a real
  person would find, and say which one.
- **You know the answer; the persona does not.** The walk is biased toward success. For each
  "yes", name the cue on screen that gets the persona there. No cue on screen means "no".
- **Report what you exercised, not what you assume** (mastepanoski). A screen you did not open
  and a branch you did not trigger are listed as not walked.
- Every "no" is confirmed by acting. A "no" from reasoning alone is labeled hypothesis.

## Critical tasks template

A critical task is one where a use error could cause harm or block care (FDA, IEC 62366-1).
Put this table in the repo's `## Critical Tasks`:

| Task (person's goal) | Possible use error | Harm if it happens | Severity (1-4) |
| --- | --- | --- | --- |
| Connect my hospital record | Picks the wrong organization; denies consent by mistake | Prep sheet misses medications | 4 |

Also write the hazard-related use scenarios the happy path skips (IEC 62366-1): decline, long
idle, return after a timeout, a second device, a shared device, no network.

## Personas template

| Persona | Knows | Does not know | Device and setting | Seed account |
| --- | --- | --- | --- | --- |
| Pre-op patient, 68 | Their medications by brand name | Clinical terms, what "FHIR" means | Phone, at home, the night before | `patient@qa.local` |

## After the walk

- Sort findings by severity, then by how many personas hit them.
- Each finding uses the SKILL.md finding format with `probe: D`.
- Agent walks are formative. They find problems early. They do not replace summative
  validation with real users.
