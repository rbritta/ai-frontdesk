# Security policy

## Supported versions

There is no release yet: fixes go into `main`. Once there is one, they go into the latest release only ([releases](https://github.com/rbritta/ai-frontdesk/releases)). Before reporting, check that the problem is still there.

## Reporting a vulnerability

Please do not open a public issue for a security problem. Report it privately through GitHub instead: on the repository's **Security** tab, choose **Report a vulnerability** ([direct link](https://github.com/rbritta/ai-frontdesk/security/advisories/new)).

Say which version or commit you used, what an attacker can do, and the smallest example that shows it. Once a fix is released, the advisory is published with credit to you, unless you would rather stay anonymous.

## What counts

ai-frontdesk answers people who write to a business, and keeps what they said and their registration in a local SQLite file. Whoever writes in is untrusted, and so is every word of their messages. These are in scope:

- a message that makes the agent read or change another person's record, conversation or draft;
- a message that makes a tool run before the subject is set, or run at all once a person has the conversation;
- a reply the model wrote reaching the person in a subject whose mode is `person` or `draft` without someone from the team sending it;
- a price, time, date, percentage or phone number in a sent reply that no source in the conversation states, where the README says the check reads it;
- a crafted message, document or tool result that makes the process crash, hang, or answer a different person;
- the publication guard (`scripts/check_public.py`) passing a file it documents that it rejects.

Not in scope: what the model writes inside those limits. A reply can be unhelpful or wrong in ways the checks do not read; [docs/LIMITS.md](docs/LIMITS.md) lists them. The business's documents and its `frontdesk.toml` are trusted: whoever can edit them decides what the agent says. The SQLite file holds every conversation, so keep it where the people in it would expect it to be kept. Messages and registrations are sent to the model provider you configure, on the terms of your account with it.
