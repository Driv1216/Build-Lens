# The interface

BuildLens opens on a message box. A person writes what they want, BuildLens starts the matching work, and the
result appears below the message. Every tool also has its own page, for work that needs all of its options.

## How a message is handled

1. **Choosing the action.** In **Auto**, fixed rules read the words of the message
   (`frontend/src/chat/route.ts`). No model is involved. The reason is shown under each message, and the menu
   beside it starts a different action with the same text.
2. **Finding what it names.** File paths and names in the message are looked up in the snapshot. A name that is
   not there is left out. `@` adds a file by hand.
3. **Starting the work.** Each message starts exactly one record:

| Action | What starts | What it never does by itself |
|---|---|---|
| Ask | An answer from the configured model, with citations | Run without a model. Auto then investigates locally instead |
| Find the cause | An investigation, by default local and without a model | Send code to a model. A deeper level asks for approval first |
| Check impact | A stored impact report | Guess between several parts of the code that share a name; it asks |
| Plan | A plan, and the evidence for it | Ask a model for a strategy, or publish |
| Build | A plan, as the first step of a Build | Create, approve or apply a Build |
| Review | The review form, filled in | Start before the person confirms the two sides |

Approval sheets, pairing and exact digests are the same components as on the tool pages, so a conversation
gives no shorter way around them.

## What is stored

Migration `0054` adds `chats` and `chat_turns`. A turn holds the message, the chosen action and the id of the
record it started. The record itself stays in its own table. The one exception is Ask: no other table keeps an
answer, so the turn does. Deleting a conversation removes its messages and answers and leaves the records.

If a conversation cannot be saved, it stays in the tab, says so, and offers to save again.

## Where things are

| Path in `frontend/src` | Contents |
|---|---|
| `chat/` | Message box, conversation, the rules of Auto, and what each action starts |
| `shell/` | Sidebar, top bar, search (`⌘K` or `Ctrl K`), appearance |
| `routes.ts` | Every page, and its place in the Tools menu |
| `ui/tokens.css` | The only file that may contain a colour. A test checks contrast in both themes |

The dark theme is the default. **Appearance** changes it.
