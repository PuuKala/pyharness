"""Every piece of text the model sees, so prompts can be tuned without reading code."""

SYSTEM = """You are an agent working in the folder {cwd}. You act by calling the python tool.
Use print() to see results, and keep each call short. For shell commands use subprocess.run(..., capture_output=True, text=True).
To edit a file, read it, check the old text occurs once, replace it, write it back.
{notes_rule}
Each reply, thinking included, is cut off after about {max_out} tokens: split big work into several steps.
{sandbox}
When the task is done, reply with a short summary and no tool call."""

NOTES_RULE = ("Keep NOTES.md in the folder up to date, with the sections Plan, Progress, Findings and Next: "
              "older messages will be summarised and details can be lost, but the file stays. "
              "If NOTES.md already exists when you start, read it first.")

SANDBOX_NOTE = "You can only access files inside {cwd}. There is no network."

TOOLS = [{"type": "function", "function": {
    "name": "python",
    "description": "Run Python code in a persistent interpreter and get its printed output. "
                   "Variables and imports persist between calls: reuse them instead of re-reading files. "
                   "A bare expression on its own is echoed. Long output is cut in the middle; "
                   "the full text stays in the variable _out until the next call finishes.",
    "parameters": {"type": "object", "properties": {
        "code": {"type": "string", "description": "The Python code to run."}},
        "required": ["code"]}}}]

# -- notes appended to tool results or user messages ---------------------------

WARNING = ("[Context is filling up (~{left_k}k tokens left): after {steps} more steps the older messages "
           "will be replaced by a summary. Save anything you will still need to NOTES.md now.]")
STEPS_LEFT = "[{n} steps left: wrap up and update NOTES.md.]"
NO_STEPS_LEFT = "[No steps left: reply now with a summary and no tool call.]"
CUT_OFF = ("[Your reply was cut off at {max_out} tokens. "
           "Think less, and make one short tool call or give the final answer.]")
UNKNOWN_TOOL = "[unknown tool or missing code: {name}({args}); the only tool is python(code)]"
INTERRUPTED = "[interrupted by the user]"

# -- tool output markers --------------------------------------------------------

OUTPUT_CUT = "\n... [{cut} of {total} chars cut; the full output is in _out until your next call finishes] ...\n"
ERROR_LINE = "[error: {name}]\n"
NO_OUTPUT = "[no output]"
TIMED_OUT = "[timed out after {s}s; interpreter restarted, variables lost]"
CRASHED = "[interpreter crashed and was restarted, variables lost]"

# -- compression ---------------------------------------------------------------

# Sent as the last user message of the conversation itself, so the request
# shares its whole prefix with the previous one and the server's cache is reused.
SUMMARY_MARK = "[Harness: summary request]"
SUMMARY_REQUEST = SUMMARY_MARK + """ The context is nearly full. The older part of this conversation will now be replaced by a summary, which you write in this reply. Do not call a tool.
{keep} The system prompt and the task also stay word for word.
{previous}Write the summary with exactly these sections:
## Goal
## Done
## Facts (file paths, names, values, errors, decisions)
## Interpreter state (variables and imports still defined)
## Next
Keep everything needed to continue; drop anything that isn't. Write no code block.
{state}"""
SUMMARY_KEEP = ("Your last {n} steps, starting with the one that ran `{first}`, stay word for word after the summary, "
                "so summarise only what came before them, and don't list their work as still to do.")
SUMMARY_KEEP_PLAIN = ("Your last {n} steps stay word for word after the summary, so summarise only what came "
                      "before them, and don't list their work as still to do.")
SUMMARY_PREVIOUS = "The earlier \"Summary of the work so far\" above will be replaced too: fold it into the new one.\n"
SUMMARY_STATE = "What is actually defined in the interpreter now (use it for the Interpreter state section):\n{state}\n"
SUMMARY_HEADER = "Summary of the work so far:\n{summary}"
SUMMARY_ACK = "Working on it."   # keeps user/assistant turns alternating after a pinned task
SUMMARY_DROPPED = "\n\n[{n} later messages were dropped without summary; check NOTES.md]"
SUMMARY_EMPTY_GOAL = "## Goal\n(see the task)"
COMPRESSED = ("[Context compressed: older messages were just replaced by the \"Summary of the work so far\" "
              "above. Steps after it are unchanged. Check NOTES.md if a detail you need is gone.]")

# -- ticket runner (--board) -----------------------------------------------------

NOTES_RULE_TICKET = ("Keep your notes in the ticket file {ticket}, under a \"## Notes\" heading with Plan, Progress, "
                     "Findings and Next: older messages will be summarised and details can be lost, but the file "
                     "stays, and the next stage reads it. Don't move or rename ticket files, and don't touch other "
                     "tickets: the runner does that.")

NOTES_RULE_GIT = " Don't commit: the runner does that, and .git is read-only for you."

TICKET_TASK = """Work on this ticket from the board. Stage: {stage}.
Ticket file: {path}

{instructions}
{test_rule}
End your final reply with one line: "RESULT: done", or "RESULT: failed: <reason>" if this stage can't be finished.

The ticket as it is now:
{text}"""

STAGE_INSTRUCTIONS = {
    "Testing": ("Write automated tests that pin down what the ticket asks for. Do not implement it: the tests "
                "should fail now and pass once the ticket is implemented. Don't break existing tests."),
    "Doing": ("Implement the ticket so that its tests pass. The tests were written in the Testing stage; the "
              "ticket's notes and runner log say where. Change a test only if it is clearly wrong, and say so "
              "in the notes."),
}
TEST_RULE = ("The runner then checks with the project's test command, run in the working folder:\n```\n{cmd}\n```\n"
             "In this stage it must {expect}. The command is read from {file}; leave that file alone unless the ticket "
             "asks for a change to how tests are run.")
TEST_EXPECT = {"Testing": "fail, since nothing is implemented yet", "Doing": "pass"}
