# Files people send

An exam, an insurance card, a referral letter. The desk keeps a file for the team and never shows it to the model.

```toml
[documents]
folder = ".frontdesk/files"        # one folder per person, outside the conversation
types = ["image/jpeg", "image/png", "application/pdf"]   # the default
max_mb = 20
person_files_day = 30              # what is kept from one person in 24 hours: the defaults; 0 is no limit
person_mb_day = 100

[[documents.kinds]]                # the documents the business asks for
name = "insurance_card"
label = "Insurance card"
about = "A photo of the front of the card."
```

A channel hands a file over with the message (`Inbound(files=(Attachment(name, media_type, data),))`; `/file path` in the console). Code checks its type, its size and its first bytes, writes it under the folder of whoever sent it, and tells the team where it is. The agent learns that a photo or a PDF arrived, and its number: not its name, and nothing of what is in it. With that it can say the file was received, record which of the business's documents it is (`file_document`), and record that one is still owed (`request_document`), so that a later conversation knows what the business is waiting for. What an exam shows is a question for a person, and the file is with the team whoever answers, the agent or a person.

Nothing is written before every limit was looked at: the file's type, what the business has kept from this person in the last 24 hours (`person_files_day` files, `person_mb_day` megabytes), its size and its first bytes. A file is kept before anything else is decided about the message, when the team has the conversation and when the person is past `[limits] person_turns_hour` too, so these two are what bounds the folder for one person:

- **The same file is kept once.** The store has the SHA-256 of every file it keeps. One with the same bytes as a file the business already keeps from the same person is not written again, whatever its name: the agent is told the number of the one it has, and the team is not told a second time. The same bytes from someone else are theirs, and a file the deployment has deleted from the folder is kept again when it arrives again.
- **Past the day's limit a file is refused.** The agent is told why, to say so to the person, and the team is told once in 24 hours for each person, not once for each file. On WhatsApp, a file from someone already at the limit is not fetched. The day is the last 24 hours, and it counts what was kept in them whether or not the file is still in the folder.

The limit is each person's. Nothing limits the folder as a whole, and nothing deletes a file.

Every key of `[documents]` is in [CONFIG.md](CONFIG.md#documents), and where the files are kept, and how a person's are deleted, in [OPERATING.md](OPERATING.md#what-it-keeps-and-where).
