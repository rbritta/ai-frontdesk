# Files people send

An exam, an insurance card, a referral letter. The desk keeps a file for the team and never shows it to the model.

```toml
[documents]
folder = ".frontdesk/files"        # one folder per person, outside the conversation
types = ["image/jpeg", "image/png", "application/pdf"]   # the default
max_mb = 20

[[documents.kinds]]                # the documents the business asks for
name = "insurance_card"
label = "Insurance card"
about = "A photo of the front of the card."
```

A channel hands a file over with the message (`Inbound(files=(Attachment(name, media_type, data),))`; `/file path` in the console). Code checks its type, its size and its first bytes, writes it under the folder of whoever sent it, and tells the team where it is. The agent learns that a photo or a PDF arrived, and its number: not its name, and nothing of what is in it. With that it can say the file was received, record which of the business's documents it is (`file_document`), and record that one is still owed (`request_document`), so that a later conversation knows what the business is waiting for. What an exam shows is a question for a person, and the file is with the team whoever answers, the agent or a person.

Every key of `[documents]` is in [CONFIG.md](CONFIG.md#documents), and where the files are kept, and how a person's are deleted, in [OPERATING.md](OPERATING.md#what-it-keeps-and-where).
