# The six kinds of evidence

Each cut row (`delete` or `consolidate`) names one kind in the field `kind`. Each kind has a claim and a proof. The opinion of a reader is not a proof, and the agreement of several readers is not a proof. A throwaway script that lists or matches tests only nominates them.

Each cut row also holds the seven evidence fields. A row with an empty field is not ready:

- `detects`: the failure that the test can detect.
- `callers`: the callers of the covered code that are not tests.
- `remaining_proof`: the stronger proof that remains, or why none is necessary.
- `history`: why the test exists (the commit or the incident that added it).
- `dead_code`: the code that the cut makes dead. A batch removes such code only when it is test code in a file that holds a test (a fixture or a helper that only the cut tests use). Production code stays, and the report lists it.
- `risk`: the risk of the cut.
- `validate`: the command that validates the cut.

| Kind | The claim | The proof | The proof record |
|---|---|---|---|
| `covered` | A kept test catches the same mistake. | A planted defect in a scratch worktree fails the subject first, then the same defect fails the keeper. Coverage of the same lines only nominates the pair. | `defect`: subject failed, keeper failed |
| `duplicate` | Two tests have the same input and the same expected result. | A script matches the pair. Then the planted defect fails both. | `defect`: subject failed, keeper failed |
| `shape` | The test cannot fail: no assertion, or an assertion that the types make always true. | A script lists the members. Each member passes on a planted defect. A test stays in the batch only when each of its assertions has the shape. | `defect`: subject passed |
| `test` | Each other case: a change detector, a mock that supplies the asserted value, a copied list, a pin on source text. | One test at a time: the full evidence fields, and a planted defect that the test does not catch, or a refactor that breaks it and changes no behavior. | `defect`: subject passed; or `refactor`: subject failed, rest passed |
| `dead-target` | The test exercises code that does not exist. | The runner or the dead-code tool shows it (see the three forms), and the test is skipped. | `unskip`: subject failed, in each form |
| `the-past` | The test asserts that a removed thing stays removed. | The assertion reads the definition of the thing itself, and no user depends on the absence. | none: the evidence fields `detects` and `callers` say it |

A speed row and a fix row need the proof `defect` with subject failed and after failed: the planted defect fails the old form and the new form of the test.

## covered

The row: `tests/test_calc.py::test_adds` is covered by the keeper `tests/test_math.py::test_add_table`. Plant `return a - b` in `add` in a scratch worktree of the commit that holds the subject. Run the subject: it fails. Run the keeper: it fails. Write the patch into `proofs/<key>.patch` and the result into the row. When only the subject fails, the keeper does not catch the mistake: no cut.

## duplicate

A script lists the pairs of tests with the same inputs and the same expected values. That nominates a pair. The planted defect then shows that the kept copy catches the mistake that the cut copy catches. The keeper exists in the baseline with the state `passed`.

## shape

A script lists the tests that have no assertion, or only an assertion such as `assert isinstance(x, list)` after `x = list(...)`. Each member gets the planted defect, and each member must still pass. A test with one real assertion beside the shape is not in the batch: give it a fix row.

## test

One test at a time, with each evidence field. The proof is a planted defect that the test does not catch (subject passed), or a refactor of the code under test that keeps the behavior and breaks the test (subject failed, and each other test of its file and the keeper pass on the refactor). A test that pins the text of a source file, a test that asserts a value that its own mock supplies, and a copy of a list that the code holds are examples.

## dead-target

The code is already gone in `base_tree`. A dead-target cut deletes the test only.

In each form, the test is skipped in the baseline and in each recorded run of the base tree. A test that passed or was flaky in a recorded run is not a dead target, because code that does not exist cannot make a test pass. A test that failed is not a candidate (a red baseline gives a report only). So each ready dead-target row has the proof `unskip`: remove the skip in a scratch worktree, run the test, and it fails. When the unskipped test fails on an assertion of live code, the skip can hide a real defect: that row is a fix row, not a cut.

The field `dead_target` has one of three forms:

- `skip`: the skip itself is the evidence.
- a path, such as `src/legacy.py`: a file that the history of the repository deleted before the baseline commit, and that is not in `base_tree`. The stem of the file is a whole word in the test's own file.
- `path::name`, such as `src/legacy.py::old_func`: a name that no file of `base_tree` holds as a whole word, outside the files of the dead-target tests. The name is a whole word in the test's own file.

A common name gives a refusal: that is the safe direction.

## the-past

The test asserts that a removed thing stays removed: a field is gone, a route returns 404, a helper is undefined. The cut is right only when the assertion reads the definition of the thing itself and no user depends on the absence. A test that guards a rule between two live structures is not this kind: keep it. A test that mixes a past assertion with a live assertion gets a fix row that keeps the live part.
