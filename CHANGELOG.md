# Changelog

## 0.49.0 - Share & Search

### Highlights

See everything you share in one place, search all your mail at once, and reach your contacts straight from their card. AI assistants can now draw, too.

### Files

- **Shared by me**: a new view with everything you share and your public links. Change who can edit, stop sharing or clear expired links from there.
- **Remove from my shares**: you can now drop a file someone shared with you from your list, without asking them.
- **Nicer public folders**: people who open your link see photos as a grid, can sort and search, download everything at once, and see when the link expires.
- **Welcome text for folders**: add a file named README.md to a folder and its text shows above the files, for you and for the people you share it with.
- **No more lost changes**: closing a document you are editing saves it or asks you first.
- See how much storage you use right in the sidebar.
- Drag a whole folder from your computer to upload it with everything inside.
- Change a folder's icon and color from its right-click menu.
- Extracting an archive now shows its progress and can be stopped along the way.
- Jump from one file to the next with the strip of thumbnails under the open file, in Files and Photos.

### Mail

- **Search all your mail at once**, across every folder and account, with the new *All folders* button.
- **More precise searches**: type `from:alice` or `has:attachment` to narrow the results. The help window lists all the shortcuts.
- **One set of labels for all your accounts**: a label now gathers messages from all your mailboxes. Labels with the same name were merged for you.
- When you add an account, a wrong password or setting is reported right away.

### AI Assistants

- **Assistants can draw**: ask for a diagram, a sketch, an icon or a floor plan, then ask for changes.
- **Choose how much an assistant thinks** before answering, with a slider next to your message.
- **Not happy with an answer?** Regenerate asks for a new one.
- Assistants no longer reply to themselves by mistake.
- Assistants can now read and edit notes that contain emojis.

### People

- **Get in touch from a contact's card**: send an email or a chat message, call, invite to an event, or see their address on a map.
- A contact's page shows the conversations you have together.

### Calendar

- The agenda now shows what is happening right now, such as a trip that ends today or a meeting that has already started.
- **Events that repeat every hour or every few minutes now appear only once**, because they could slow Workspace down for everyone. Events that repeat daily, weekly, monthly or yearly do not change.

### Faster

- Search is up to 5 times faster when there is a lot to search through.
- New messages and reactions show up faster in Chat.
- Large photo libraries stay smooth however far you scroll, and large address books open faster.
- Suggestions appear right away when you type a recipient, even in a very full mailbox.

### Security

- After ten different wrong passwords, sign-in to an account is paused for up to 15 minutes, so nobody can keep guessing yours.

### Fixes

- When you write in a thread while the conversation is still loading, your reply no longer ends up in the main conversation.
- Links that contain parentheses, such as some Wikipedia pages, open correctly from Chat.
- Downloaded files keep their name when it is written in Japanese, Cyrillic or another alphabet.
- *Paste into folder* now pastes into the folder you picked.
- A file no longer stays locked for others after you close it.
- File names stay readable when the properties panel is open.
- You can paste a list of email addresses as recipients, one per line.
- More of the interface is available in French.

## 0.48.0 - Faster, Everywhere

### Highlights

Workspace is much faster on large libraries and busy servers, and Chat, People and the installed app finally feel at home on a phone. Storage gets easier to manage too: quota warnings, one-click cleanups and lossless JPEG XL compression.

### Files

- **Free up space from the storage analysis**: empty the trash, trash every extra copy of your duplicates or optimize every file that can be made smaller, in one click. Files ticked in the largest files and duplicates lists can be trashed, moved or optimized together.
- **Optimize JPEG photos into JPEG XL** without any loss, about 17% smaller, from a selection in Files or Photos. The file keeps its shares, tags, albums and comments, and the original goes to the trash, where it can be restored.
- JPEG XL images are supported everywhere: thumbnails, the image viewer and the Photos library, in every browser.
- You get a notification when your storage, or a group's, reaches 80% and then 95% of its quota, with a link to the Storage view.
- Select all in a very large folder selects the whole listing at once, without loading every page first, so tens of thousands of items can be trashed, moved, starred or downloaded together.
- Uploaded files appear in the listing one by one as they land, instead of all at once when the whole queue is done.
- The properties of a photo or a video end with a **Show in Photos** link that opens it in the Photos timeline, on the day it was taken.

### Chat

- **Catch up faster**: All and Unread tabs, a *Mark all as read* button, and Alt+Shift+Down / Alt+Shift+Up to jump to the next or previous conversation with unread messages. The browser tab shows the unread count, leaving out conversations set to notify of nothing.
- **On a phone, the conversation list takes the whole screen** and the open conversation replaces it, like a messaging app. A bar at the bottom holds a New button to start a conversation or an AI chat.
- Group admins can delete any message of their group, such as spam or a message posted in the wrong place.
- Changes to a group (members joining or leaving, a new name, a new admin) show on everyone's screen right away and leave a line in the conversation.
- Messages are now limited to 20,000 characters. The composer counts down near the limit and offers to send a longer text as a Markdown file instead.
- Reading a reply in the thread panel clears the conversation's notification, so your phone no longer rings for it a minute later.

### AI Assistants

- Assistants can now work with your files: browse folders, search by name, size or date, write text files, and move, rename, copy or trash several files at once, with the same permissions you have.
- While a reply runs, its bubble shows which round it is on, a running clock and what the model is doing. A very long reply now stops cleanly and keeps the work it had done, and asking it to continue picks up from there.
- The steps of a reply stay in view as they run, and a step that failed (a file it cannot open, an unknown colleague) is shown as failed.
- The generation details call their speed figure "Throughput" and explain what it measures.
- Adding a mail account no longer floods the assistant: the messages of the first sync are sorted and scanned for events during your night.

### Photos

- **Recently added** lists the library by upload date, so an imported backup of old photos or a screenshot without a date shows up on top.
- Automatic tags reach far more photos, with twice as many tags to choose from. A tag you removed is never added back.
- Sensitive photos can be hidden entirely instead of blurred, from the Photos preferences.
- When a person is linked to a contact with a birthday, their page and the "People in this photo" dialog show how old they were.
- Faces and silhouettes get a right-click menu to open their photo or set them as the person's cover, one at a time or for a selection.
- After jumping to a date, scrolling up loads the newer photos above it.

### Projects

- **Complete a task in one click** from backlog and list rows, board cards and the dashboard's Today card, with an undo in the confirmation.
- A task reference like WR-42 becomes a link to the task in task descriptions, comments, chat messages and notes, for anyone who can open it.
- Several French labels read more naturally.

### People

- Contacts can be sorted by name, by recently added or by most contacted, each with its own section headers. Your choice is remembered.
- On a phone, address books and lists are filter chips above the contacts, and a bottom bar holds Import, New contact and More, so all of them can be reached.

### Calendar

- The event panel is redesigned: it leads with the time, reads more clearly, and puts Edit or your answer to the invitation within reach.

### Installed app on phones

- The app is no longer drawn under the phone's status bar and gesture bar: the bottom bars, the chat composer and the last entry of a context menu stay clear of them, including right after launch.
- The search opened from the navbar covers the whole screen again, and tapping outside the results closes it.

### Interface

- The command palette finds commands without accents and in your language: "reunion" finds "Nouvel événement".
- The sign-in form is tighter, can show the password, keeps your username after a failed attempt and works better with password managers.
- Module sidebars share one header height, and the controls in the corners of photo and file cards line up.

### Performance

- **Search is much faster** on large libraries in every module: from about a second to a few hundredths for typical queries.
- **The Photos timeline is much faster on large instances and large libraries**, and no longer slows down as other people add photos. The same goes for the Shared with me list.
- Pages and API calls are faster overall, task lists answer about 1.5 times faster, and long lists draw their icons sooner.
- Tabs left open for a long time, Chat especially, no longer keep growing in memory.
- Your presence and phone notifications follow what you actually do in the browser: a calendar or contacts app syncing in the background no longer keeps you online.

### API

- **The REST API no longer accepts your account password.** Checking it took about 200 ms on every call. Scripts that signed in with a username and password now need an API token.
- Scripts can follow what happens in your workspace through the live event stream with an API token, narrowed to the events they need.
- Similar photos and the search by description are available through the API.

### Security

- Answering No to an assistant's confirmation, or leaving it unanswered, now really cancels the email or file change it asked about.
- An open page stops receiving live updates within a minute of signing out elsewhere, a password change or the account being disabled.

### Fixes

- Going back to a Files folder no longer shows an unstyled page.
- A photo whose content was replaced shows its new thumbnail right away.
- Moving a file or folder from a group folder to the root of your own files works again.
- A folder with the same name as one in the trash can be moved, renamed or restored without mixing up their files.
- Saving a document that was moved to the trash meanwhile is refused instead of reporting success.
- A folder copy says which files it left out because they are in quarantine.
- A star, pin or rename made while the listing was refreshing no longer disappears.
- A reply written in the thread panel while it was loading shows up right away.
- In Projects, the closed sprint switcher no longer takes the clicks meant for the first rows of the page.
- Photos opens again for people east of UTC when the library holds a photo dated on the last day of year 9999.

## 0.47.0 - Polish & Consistency

### Highlights

Huge folders now open in a moment and load as you scroll, project boards update live for everyone, and any chat message can be shared as a link. Pages also keep your place when the connection drops, and every module of the REST API now follows the same conventions.

### Files

- **Large folders open fast.** The listing loads a page at a time as you scroll, already sorted and filtered, so a folder of thousands of files no longer freezes the page, and ticking a checkbox in it answers right away.
- Any public link can be shown as a QR code, to scan from a phone or download and print. A password-protected link still asks for its password.
- The Default sort preference uses the same menu as the Sort button, so folders can open newest first. A sort picked from a listing now lasts the visit, and the preference decides how folders open.
- "Upload folder" recreates the folder and its subfolders instead of dropping every file into the current folder.
- The image viewer supports the shortcuts its tooltips mention: + and - to zoom, 0 to reset, R to rotate.
- The blur of sensitive previews can be set from the Files preferences too, not only from Photos.
- Pages opened from a public link (shared files and folders, drop links, public albums, polls) have a quieter look and follow your system's light or dark mode.
- On a phone, the Files sidebar opens as a drawer from a menu button, like Notes and Mail, instead of a narrow icon rail.
- **The WebDAV mount now opens on three folders: My Files, Groups and Shared.** Each file has an address of its own, so a shared file can no longer be confused with one of yours that has the same path, and a lock you take no longer blocks other people's files. Sync clients and mapped drives see the new top-level folders.

### Chat

- Link to a message: *Copy link* in the message menu opens the conversation right on that message, however far back it is. Search results open their message the same way.
- A conversation can be linked to any group of the instance, not only yours, so channels can span teams (one of the groups still has to be yours).
- Removing a reaction or unpinning a message now updates everyone else's screen live, including the thread panel.
- Your own messages no longer carry an avatar, and consecutive messages from the same person stay grouped under one name.

### Mail

- Drafts in the Drafts folder can be reopened, edited and sent, wherever they were written. Sending deletes the draft.
- Replies go to the message's Reply-To address when it has one, so answers to mailing lists and contact forms no longer bounce off a no-reply address.
- Discard in the composer really discards, including a draft an autosave had already stored.
- The account header shows a warning when the last sync failed, with the error behind it.
- Read messages are easier to read in the list, and the reader toolbar groups Reply, Archive and Delete actions.
- "Confirm before delete" now also applies to moving a message to the Trash.

### Projects

- **Boards stay in sync between members.** When someone changes a task, every other member's open board, backlog, timeline and task panel updates on its own, without a reload.
- A project can be shared with any group, like a file or an album.
- A task planned for a later sprint joins the running sprint when it reaches the board instead of disappearing, and dropping a checklist item onto another works.

### Notes

- The journal gets a month calendar: days with a note are marked and open in one click, and an empty day offers to create one.
- Notes in a group folder or shared with you show up in the Notes search and open in the Notes editor.
- A long editing session no longer fills the note's history with dozens of "Updated" entries.
- Inline code is readable again, and "New subfolder" is offered at every depth.

### Calendar

- In the month view, timed events sit on a light tint of their calendar's colour and recurring events show a repeat icon. Week headers read "Mon 16".
- Removing a poll slot tells the people who voted for it, and re-sending a poll invitation only reaches people not invited yet.
- A newly added calendar feed shows its events right away instead of at the next periodic sync.

### Photos

- The timeline scrolls about twice as smoothly, without a hitch each time more photos load.

### Across all modules

- **A new Time format setting** under Settings, Language & region shows times in 24-hour or 12-hour format in every module. It replaces Calendar's own preference.
- Sidebars, rows and titles share one size and density across modules, so more files and contacts fit on screen.

### Reliability

- Pages keep your place when the live connection reconnects: loaded mail and notes, older chat messages, the agenda's scroll position, files you selected, notifications loaded with Load more, and text you are typing in a project.
- All your open tabs now share one live connection, and tabs in the background wait until you return to refresh, so many open tabs no longer slow things down.

### API

- **Every module of the REST API now follows one set of conventions**: lists, filters, paging, batches and error messages work the same way everywhere. This is a breaking change for scripts written against the previous API, so update them using the interactive documentation, now at /api/schema.
- Scripts that call the API with a token now get your timezone and language, like the browser.

### Security

- Stricter permissions throughout: password-protected links no longer put their unlock code in the address, comment notifications only reach people who can still open the file, and mail accounts can no longer point the server at its own private network.

### Fixes

- The Usage tab in Settings shows your real counts instead of zeros.
- PowerPoint and OpenDocument presentations have an icon again.
- The temperature unit can be changed in the dashboard preferences without the panel closing.
- An edited chat message no longer shows "(edited)" twice, and "Leave conversation" is no longer offered where it did nothing.
- Saving the same mail attachment twice to a folder keeps both copies.
- Outline buttons keep their border when hovered or selected.

## 0.46.0 - Mail & Today

### Highlights

Mail grows up: archive, report spam, forward with attachments and see at a glance which messages you answered, with deleted mail now kept in the Trash. The dashboard opens on a single Today list of everything that needs you today.

### Mail

- **Deleted messages go to the Trash** on your mail server, as the confirmation promised, instead of being erased for good. A message is only deleted permanently from the Trash itself.
- Archive a message (E), report it as spam or mark it as not spam (!), download it as an .eml file or look at its headers, for one message or a whole selection.
- Replying marks the original as answered, here and in your other mail apps. A reply arrow shows in the list and a "Replied" mark next to the date, and messages you answered from your phone come in marked too.
- Forwarding a message carries its attachments: they open in the composer, where you can remove any you don't want to pass on.
- **Remote images are blocked until you allow them**, for one message or for every message from a sender. Loading them told the sender when and where you read their mail. Messages also show in a sealed frame, so an email can no longer restyle the app or draw a fake sign-in screen over it.
- Pictures embedded in an email (logos, screenshots pasted into Outlook or Gmail) show inside the message instead of being listed as attachments, and messages sent as HTML only get a preview line, are found by their words and are quoted on reply.
- Every attachment is imported, including files Apple Mail places in the body and forwarded messages, and the paperclip and the Attachments filter no longer flag newsletters or invitations that have none.
- New messages in Spam or Trash no longer notify you, and invitations are no longer picked up from Spam, Trash, Sent or Drafts, so a meeting you sent from your phone no longer comes back as one to accept.
- Folders with accented names can be created and renamed, messages in unusual character sets are imported, very large folders keep their read and starred marks in step, and sent attachments keep their type and their non-English file names.
- Reply all from the context menu keeps every Cc recipient and quotes the whole message.

### Dashboard

- A new **Today** card lists what needs you today in one place: overdue and urgent tasks and urgent mail first, then today's events, tasks due today, starred mail and unanswered invitations. Quick filters narrow it to the urgent items or to one app. It replaces the event strip and the My Tasks list.
- The usage popover shows a tile for every module you use, Notes and Projects included, with a cleaner layout.
- The weather icon switches to night at sunset where the forecast is, not at fixed hours, and a new preference shows temperatures in Celsius or Fahrenheit.

### Calendar

- The agenda view is redesigned as a dated schedule list: a date column, start and end times and a detail line on each row, easier to read in both themes.
- Subscribed calendars and emailed invitations keep a recurring series whole when one occurrence is moved or cancelled, and cancelling a single occurrence by email cancels only that one. Events from feeds and invitations also keep their attendees.

### Files

- A folder's Modified date now changes when something is added, removed, renamed or moved inside it, like a folder on your computer, so sync clients notice the change.
- When a file can't be shown in the page (a PDF on Android, a video the browser can't play, a document the editor can't reach), a clear card shows the file with Open and Download buttons, instead of a blank grey frame.

### Notifications

- Notifications reach a phone that was asleep or offline when they were sent, instead of being dropped.
- A slow push service no longer delays notifications to your other devices.

### Security

- Links, calendar feeds and web pages the server fetches for you can no longer be used to reach services inside the server's own network, and chat no longer reveals whether a message from another conversation exists.

### Fixes

- Signing in to a mail account through a custom single sign-on provider now works.
- Automatic photo tags and the default import folder are named in your language.
- AI bots without a picture get the same default avatar everywhere instead of an off-center icon.
- On a phone, the dashboard's buttons no longer cover your name in the greeting.
- Load more in the notification list no longer shows the same notifications twice.

## 0.45.0 - Workspace in French

### Highlights

Workspace now speaks French: pick it under Settings, Language & region, and the whole interface follows, down to notifications and the AI assistants' replies. Dragging a task on a board also shows exactly where it will land.

### French

- The whole interface is now available in French: Files, Notes, Chat, Mail, Calendar, People, Projects, Photos, the dashboard and the settings. Choose your language under Settings, Language & region.
- Notifications and emails are written in each recipient's own language, whoever triggered them, and a new project's default columns are named in its creator's language.
- The AI assistants answer in your interface language by default, and their messages and errors are translated too.
- Keyboard keys in the shortcut help dialogs read as printed on a French keyboard (Échap, Entrée, Suppr), and file sizes shown during uploads and selections follow your language.
- Wordings that read as literal translations were rewritten throughout, so the French sounds natural.

### Projects

- Dragging a task on the board or in the backlog shows where it will land before you let go: the card moves into a placeholder, the target column is outlined and the other cards make room. A task dropped outside every column slides back to where it was.

### Mail

- Your mail password is never sent unencrypted anymore. An account with SSL turned off now encrypts its connection before signing in, and every connection checks the mail server's certificate. **An account whose server offers no encryption or presents an invalid certificate stops connecting** until the server is fixed: this protects your password from anyone listening on the network.
- When the mail server refuses to mark a message read or starred, a warning tells you, instead of the change silently coming undone at the next sync.

### Interface

- Buttons, inputs and checkboxes look flat in every theme, without the gradient some themes added.
- Windows and Linux users now see Ctrl K in the search bar instead of ⌘K, and keyboard shortcut chips are centered again.
- Menus are back to their usual size: the user menu shows your name again and context menu rows are easier to read.
- Module icons sit in an even frame in the navbar, on the dashboard and in the module switcher.

### Fixes

- Ticked checkboxes on mosaic tiles show as checked again, disabled buttons no longer look clickable, and colored buttons react to the pointer again.
- Voting on a poll while its owner removes a time slot no longer fails: your votes on the other slots are kept.
- A picture rotated or cropped right after upload no longer keeps the thumbnail of the unedited image.
- The calendar preferences button no longer spills over the calendar in French.

## 0.44.0 - Photos & Sync

### Highlights

Meet Photos: your pictures and videos in one timeline that recognizes people, tags what it sees and puts your trips on a map. Your calendars and contacts now sync with your phone too.

### Photos

A new module for the photos and videos already in your files, with nothing to import or copy.

- **Timeline:** every photo and video in one timeline, sorted by the day it was taken. Photos open full screen, and a picture with no date in its metadata is dated from its file name. Camera RAW photos (DNG, CR2, CR3, NEF, ARW and more) have their thumbnails and open like any other photo.
- **Albums:** gather photos into personal or group albums, and play an album, or whatever the viewer is showing, as a slideshow.
- **Shared photos:** a tab shows the photos other people shared with you, and each of your groups has its own library.
- **People:** faces are recognized and grouped into people you name once. Someone seen from behind or too far away is found by their body and clothes. The Review page then asks "Is this Léa?", and nobody is ever named without your answer.
- **Search:** photos and videos are tagged automatically with what they show (a dog, a beach). You can search the library by describing a picture, or find the photos similar to one.
- **Map:** a Map page places every located photo, with a slider to narrow it to a period, and each photo shows its spot in its properties. Maps stay off until you turn them on, because the map server learns which places you look at.
- **Editing:** rotate and crop from the viewer and go back to the original at any time. You can also correct the date and location of a whole batch: shift the time of a camera on the wrong clock, set one date for scanned prints, or place photos from a map link. Your files themselves are never rewritten.
- **Privacy:** sensitive photos are blurred in the grid, at the level you choose, and unblur when you hover them.

### Calendar & Contacts

- Sync your calendars both ways with the calendar app of your phone or computer (iPhone, Mac, Android with DAVx5, Thunderbird). Any calendar can also be shared as a read-only subscription link, which you can revoke.
- Contacts sync the same way with your phone's contacts app: your own address book and the one of each of your groups.
- Dates now follow each person's own timezone everywhere: all-day events no longer show up a day early or vanish in the evening, depending on where you live.

### Files

- E-books (EPUB, MOBI, AZW3, FB2, CBZ) open in a reader with a table of contents, page turns and adjustable text size.
- Create shortcuts to files and folders, for example to file something shared with you in one of your own folders. A shortcut keeps working when its target is renamed or moved.
- Files now open in place of the listing instead of in a pop-up, with the folder path still above. A Properties button (or Ctrl+I) shows the details beside the file, and the viewer says which folder the file sits in.
- Moving, copying, trashing or restoring many files at once runs in the background, with its progress in a new Operations panel. A file that cannot go through is reported with its reason while the rest carries on.
- On Android and Windows, the installed app appears in the system share menu: share files from another app and pick the folder they go into.
- Uploads survive the screen locking or a quick switch to another app, and pick up again by themselves when the network comes back. An upload stuck on a dead connection is retried instead of hanging.
- A freshly uploaded picture shows its thumbnail right away, and refreshing a large folder during an upload is many times lighter.
- PDFs and office documents show their title, author, page count and dates in their properties, and search finds a document by its title or author.
- Videos and audio files show their dimensions, length and codec in their properties.

### Notes

- Embed a file from Files in a note: images, videos and audio show inline, other files as a card. Type `![[` or drag a file onto the editor. Embedded files also show up in the notes graph.

### Chat

- Group conversations now have admins. Adding and removing members, renaming the group and changing its description or picture are now reserved to them, so a removed member can no longer be invited back by anyone and a group always keeps someone in charge. The creator is the first admin, and the oldest member takes over when the last admin leaves.
- On a phone, the conversation menu (pin, regenerate title) now opens from a button in the conversation header.

### Search

- Searching no longer depends on accents: "helene" finds "Hélène" and "reunion" finds "Réunion", in conversations, people, mail recipients, albums, notifications and file filters.

### Interface

- Every dialog now opens with the same header, with its icon and title.
- Actions that only appeared on hover are now reachable on phones and tablets.
- Module pages start loading when you rest the pointer on their link, so switching modules feels instant.
- Online status updates use far less traffic, and only tell you about the people a page actually shows.

### Security

- An HTML or SVG file opened from its link now downloads instead of opening as a page, so a file cannot run code with your session. The in-app viewers still show them.
- A bot can no longer change or cancel another member's goals and scheduled messages.

### Fixes

- Several emails about the same event no longer create the same calendar event two or three times under different titles.
- The bot's typing bubble stays up for as long as the reply is being written.
- Pinning a folder by drag works when another folder is already pinned.
- On a phone, the browser's back button closes the properties panel instead of leaving the page.
- A cancelled bot reply is no longer posted anyway, and "mark all read" in Mail no longer comes back unread on the next sync.
- Very large mail folders sync again.
- The shared poll page counts your own vote in its participant count.
- Reopening the new task dialog while a task is still being saved no longer leaves the Save button disabled.
- Closing the upload panel with uploads in progress asks for confirmation again.

## 0.43.0 - Uploads & Privacy

### Highlights

Uploads are faster and no longer start over when your connection drops, and big folders open in a fraction of the time. Your workspace is also more secure, with stricter permissions across the apps.

### Files

- A large upload interrupted by the network now picks up where it stopped instead of sending the whole file again. Very large files also get through networks that used to reject them.
- Several files now upload at the same time instead of one after the other, so a folder full of small files goes up much faster. The end of a large upload is quicker too, and the panel says "Finishing up" instead of showing a full bar that looks stuck.
- When an upload runs into many name conflicts, you can apply your answer to all the remaining ones at once instead of answering a dialog per file. The upload panel also gains "Keep all", "Discard all" and "Retry all".
- Large folders open about twice as fast, and a folder where many files carry tags no longer freezes the browser.
- Folders full of pictures are lighter in the mosaic view: thumbnails load at the size they are shown, and ticking a checkbox responds instantly even with thousands of items.
- Files in the trash show their thumbnails again and can be opened to check their content before restoring them.
- On a phone, the folder header no longer runs the breadcrumb under the New button: the folder name and its action now sit on their own line.

### Chat

- The message box now shows your formatting as you type: bold looks bold, lists look like lists, and the toolbar buttons and shortcuts switch a style on and off. Prefer writing the markdown yourself? One click on the toolbar switches back, and the choice is remembered.

### WebDAV

- Mounted drives show your real storage space, instead of the free space of your own computer's disk. Saving a document repeatedly from an editor no longer eats into your quota with every save.

### People

- Searching contacts no longer depends on accents: "helene" finds "Hélène", in People, in the search palette and when writing an email.

### Reliability

- The workspace stays responsive with many tabs open, and pages no longer hang while heavy work runs in the background on small servers.
- Pages full of thumbnails no longer push the server to run out of memory.

### Fixes

- Sorting in the mosaic view of Files works again: tiles follow the sort you pick.
- The status bar at the bottom of Files keeps the same height when you open a subfolder.

## 0.42.0 - Featherweight

### Highlights

Your workspace now needs much less memory to run. It fits comfortably on a smaller server and has more headroom when many files arrive at once.

### Performance

- Everything that happens behind the scenes (preparing previews of your photos and documents, syncing your mail, sending your notifications) now uses about half as much memory when the workspace is idle, and a third less when it is busy.
- A big batch of uploads no longer leaves the server short on memory once it is done: what the work needed is freed right away.
- On a large server, the workspace no longer reserves memory for processing power it isn't allowed to use.

### Interface

- Checkboxes stay grey until you check them, so what you selected stands out in a long list.

### Fixes

- AI assistants can move their goals and scheduled messages to a new time again.
- The Mail rules dialog and the signature's Save button now use the Mail colour like the rest of the app.

## 0.41.0 - People & Address Book

### Highlights

Your workspace now has an address book. Keep your contacts and your team's in one place, bring them in from your phone or another cloud, and find them right where you need them: when writing an email and when inviting people to an event.

### People

- New People app: an address book for you and one for each of your groups. Every contact can hold several emails, phones and addresses, a picture, a title and an organization, and can be linked to a workspace account. Gather contacts into named lists, search them, and edit any field in place.
- Import a `.vcf` file exported from your phone, Google Contacts or Nextcloud into your own address book or a group's. Contact groups become lists and pictures come along. Importing the same file again updates your contacts instead of duplicating them.
- Export a single contact, a list or a whole address book as a `.vcf` file. The export dialog tells you how many contacts and lists it covers before downloading.
- Hand a contact to someone by showing it as a QR code: they point their phone's camera at the screen and the contact lands in their phone. The code can also be downloaded as an image.

### Mail

- Typing in the To, Cc or Bcc field now suggests your contacts first, then workspace accounts, then the people you have exchanged mail with. A contact with several addresses shows each one on its own line, so picking the second is a single click.
- Add someone to your contacts straight from the suggestions, or from the card that appears when you hover a sender or recipient. When the address already belongs to a contact, that card shows the contact's details and a link to it.
- "Sync now" no longer keeps the page waiting while the server talks to your mail provider: the spinner simply stays up until the sync is done. Sending a message is also quicker, since it no longer waits for the Sent folder to refresh.
- Sending a message with large attachments is lighter on the server. Attachments totalling more than 25 MB are now refused with a clear message before anything is sent.

### Calendar

- Invite people from your address book. The invitee field searches workspace accounts, contacts and contact lists at once. A contact without a workspace account is invited as an external guest on their email address, and picking a list invites every member in one go, telling you which ones could not be invited.

### Files

- The toolbar now stays on a single line whatever the width of the window, the zoom level or whether the properties panel is open. Filters, sort and view options move into their own menus, active filters show as removable chips, and on a phone those menus open as sheets from the bottom of the screen.
- Uploads get a proper panel. Each file shows its own progress, you can pause the queue, cancel or retry a single file, and settle duplicates without a dialog per file. Adding more files while an upload is running no longer confuses the counter, and files keep going to the folder they were dropped into even if you browse elsewhere.
- Protecting a share link with a password now offers a generated one, shown in clear so you can pass it on with the link.
- On a public link that accepts uploads, a file dropped while another file is open now lands in that file's folder instead of failing.
- Very large text files (over 5 MB) open as raw content in a new tab instead of freezing the browser in the viewer.
- Emptying a large trash is faster and lighter on the server.

### Search

- A new "Mine only" switch in the search palette hides results coming from groups, shares, subscriptions, invitations and other people's projects. The choice is remembered, and when it finds nothing the palette offers to search everything.
- Search now finds every file you can open, including those in your group folders and those shared with you, one of your groups or one of your projects. A file shared with you opens in "Shared with me".

### Chat

- Right-click a message for Reply, Add reaction, Copy text, Pin and, on your own messages, Edit and Delete. It works in the conversation, in threads and in voice rooms.
- Web push on your phone is no longer silenced by a workspace tab left open on another computer. Messages arriving while you are away from that tab stay unread until you come back to it.

### Dashboard

- The activity feed always shows what others did recently, even after you uploaded or moved many files yourself, and it loads much faster for people with large libraries.

### Interface

- Every app now has its own colour, the same in the light and the dark theme, so no two apps look alike.

### Fixes

- "Open" on a folder in the mosaic view of Files works again.
- The avatar in the navigation bar updates right after you change your profile picture.
- In chat, the search panel focuses its input on desktop, the group picture cropper shows up again, and attachments opened from a thread can be browsed with previous and next.
- The project sidebar counters, such as the Backlog badge, update after a task action instead of waiting for a page reload.
- The upcoming events row on the dashboard lines up with the widgets below it.
- The chat composer no longer shows a second border inside its own while you type.

### Infrastructure

- The metrics endpoint now reports the whole instance rather than whichever worker answered, so counters no longer seem to go backwards between scrapes.
- Web and background workers use noticeably less memory. Two new settings, `CELERY_WORKER_MAX_MEMORY_PER_CHILD` and `CELERY_WORKER_CONCURRENCY`, cap how much the background workers can grow, and the attachment limit for outgoing mail can be changed with `MAIL_MAX_ATTACHMENTS_SIZE`.
- WebDAV refuses a listing of a whole tree in a single request, as most servers do. Mounted drives on Windows, macOS and Linux are not affected.
- Interactive work such as bot replies and notifications now goes ahead of periodic syncs and housekeeping when the server is busy.

## 0.40.0 - Timeline, Tags & Drag and Drop

### Highlights

Move files by dragging them where they belong, share a file with a whole group, and finally find your way around tags. Projects gain a timeline with milestones, bulk edits straight from the backlog, and tasks that link to live workspace files instead of copies.

### Files

- Move files and folders by drag and drop. Drop them onto a folder in the listing, an ancestor in the breadcrumbs, or the "My Files", pinned and group entries of the sidebar. Dragging a selected item carries the whole selection. A folder you cannot write to refuses the drop, and name clashes are resolved the same way as with cut and paste. The folder under the pointer lights up softly rather than growing a heavy frame.
- Share a file with a group, not only with one user at a time. Someone who joins the group later sees the file right away, and someone who leaves loses it, with nothing to synchronize.
- Tags get a home. The Files and Notes sidebars now list your favourite tags, and a tag manager opens from the section heading: search every tag with its usage count, star it into the sidebar, open it, rename it, recolor it, merge it into another one or delete it, and purge every unused tag at once. Clicking a tag chip in the listing, in a file's hover card or in the Notes list opens the tag view. The section says so when you have no favourite tag yet, and can be hidden from the module preferences like the pinned and group sections.
- The properties panel now lists a folder's public links too, with the link mode shown as a badge, and offers "Manage links" when there is none yet.
- On a public link that accepts uploads, a file dropped while browsing a subfolder now lands in that subfolder instead of the link's root, the drop zone names the folder, and the listing refreshes once the batch is done.
- Two people editing the same file can no longer overwrite each other silently. The lock an editor takes is now honoured on every way of writing a file, WebDAV included, and a save whose file changed underneath it is refused instead of applied. A transfer cut off partway no longer leaves a file with bytes that are neither version.

### Projects

- Timeline view. Epics take an optional target date and act as milestones: a dated epic is a marker on the new Timeline tab, shows its date and progress on the overview and in the project settings, and groups its tasks ahead of the undated ones. Tasks get an optional start date, so a task with both dates draws as a bar and a due-only task as a point. Zoom between week, month and quarter; the filter bar applies, so a filtered timeline stays shareable by URL.
- Bulk edit from the backlog and the all-tasks list. Select tasks and assign or unassign a member, add or remove a label, set the priority or the due date, or delete them after a confirmation that says how many. Someone put on several tasks at once gets one notification rather than one per task.
- Link workspace files to a task. Linking shares the file with the project and pins it on the task; nothing is copied, so renames and edits follow through and every project member can open it. The share shows on the file like any other and can be changed or revoked from there. Removing the last link to a file in a project lifts the share, unless it was granted on the file itself before any task linked it.

### Chat & AI Assistants

- See what a bot reply cost. An info icon next to the reasoning line, or at the bottom right of a reply that used no tool, reveals the model, the prompt, completion and total tokens, the time spent waiting for the backend and the resulting output speed. The figures cover the whole run, tool rounds included.
- A long unbreakable string in a bot's tool details, such as a URL, a hash or compact JSON, no longer runs out of the message bubble.
- Asking the assistant what is coming up no longer fails as soon as an all-day event is in the window, and all-day events are reported on their day rather than at a shifted midnight.

### Account

- Changing your password now shows a strength bar and a one-line verdict under the new-password field, with a hint about what makes it weak. Advisory only: the server's password rules remain the gate.

### Fixes

- Live updates are no longer lost. A file lock release or a change notification could vanish when a second tab was open or after a reconnect; every open tab now sees every event, and a tab that reconnects catches up on what it missed.
- The tag and group folder headings in the Files sidebar no longer stick out of the rail for a frame when the sidebar collapses.

## 0.39.0 - Sharing, Search & Reports

### Highlights

Folders can now be shared by link, including a drop mode where anyone can send you files without an account. Search finally reads what is inside your documents, Projects gains the flow reports a team needs to see how work actually moves, and the assistant can now answer your mail and fix the meetings it books.

### Files

- Share a folder by link. A link can let recipients browse the folder and open what is inside, let them drop files in without an account and without seeing what is already there, or both. Set a per-file size cap and a maximum number of uploads, alongside the password and expiry you already had. A file opened inside a shared folder gets its own address, its own viewer, and arrows to walk through its neighbours.
- You are notified when someone sends files to a shared folder, once per batch rather than once per file.
- Large folders open without freezing the page. A folder of over a thousand entries used to leave the browser unresponsive for a long time; it now shows a loading overlay for the wait, and the wait itself is much shorter. Folders above 200 entries also regain their context menu, favourite toggle and bulk bar, which used to vanish there.
- Downloading a large selection as an archive is no longer refused above 200 items, and when the server does decline a download it tells you why.
- Uploads can now be scanned for malware. When enabled, a flagged file is quarantined: it cannot be downloaded, previewed or shared by link, stays out of search, cannot be attached to a message, an email or a task, and is not readable by the assistant - while remaining visible to its owner so nothing silently disappears. An administrator can clear a false positive, with a note of who did it and why, and a file whose content changed after a verdict is scanned again. Scanning is off by default and never slows an upload down.
- Storage quotas are now enforced. The per-user and per-group limits were displayed but never applied; they now stop an upload, a note, a copy or a WebDAV write that would exceed them, and every usage figure in the app reports the same number. Limits are editable by an administrator.
- A file restored from the trash could come back with another file's content, when a new file had reused the trashed file's name in the meantime. Trashed files are now kept apart from the live tree, so their bytes survive.
- Importing from Nextcloud brings your favorites and tags along with the files.
- "Properties" now sits last in the context menu, just above "Delete", on files and folders alike.

### Search

- Search inside documents. Notes, text files, PDFs, Word, Excel and PowerPoint files and their OpenDocument equivalents are now found by what they contain, not only by their name. File name search is also ranked by relevance and ignores accents.
- The search panel tells you what is going on: placeholder rows while the first results load, a progress bar while a refined query runs, a clear message when the request fails, and a hint when the query is too short.
- Press Ctrl+Shift+K (Cmd+Shift+K on a Mac), or start a query with `>`, to search actions only: the apps and what they can do, without files, notes or mail in the way. Results appear instantly from the first character.
- A note no longer shows up twice in the global search, once as a file and once as a note.
- Tags on search results look like tags everywhere else in the app, and follow the light and dark theme.

### Projects

- Flow reports on the analytics page: cycle and lead time with a distribution of how long tasks take, a cumulative flow diagram over the last twelve weeks, and on scrum projects a sprint burndown with a sprint switcher and the velocity of closed sprints. Reports replay the task history, so a deleted task still counts in the sprints and weeks it took part in.
- Filtering the board, switching sprint or moving between project views now shows a loading veil instead of a page that seems to ignore the click.
- Task lists on scrum projects load faster.

### Mail

- Merge duplicate folders. When your provider forces its own Trash, Sent or Drafts next to the one you created, declare them synonyms from the account menu: one folder shows all the mail, carries the combined counts and receives what the app files from then on, and the aliases leave the sidebar. Nothing is moved on the server, and the mapping can be undone.
- Tell the AI what each label means. Every label can carry a one-line description, and the assistant reads it when it sorts your mail - so a label named after your own workflow, like "Client X" or "Follow-up", gets the right messages without guesswork.
- The AI sorts mail with more context: whether the message was addressed to you directly or sent to a list, where replies would go, which folder it sits in, and whether it carries attachments, a calendar invitation or is part of a thread.
- Every account gets a "Suspicious" label, so the assistant can flag phishing, scams and unsolicited mail that slipped past your provider's filter.
- AI sorting no longer fails on batches where the model takes long to decide; a batch that is cut short is reported as such instead of being silently discarded.

### AI Assistants

- The assistant can handle your mail: draft a message, reply to one, and triage an inbox. Sending is a separate permission, off by default per assistant, and always goes through a confirmation where you see exactly what would go out.
- It can also fix what it books: change or cancel an event, answer an invitation, create a scheduling poll and read its results. Cancelling a series, or only one occurrence of it, is always an explicit choice.
- Send a voice message to a bot and it understands what you said, instead of answering that it cannot listen to recordings. Needs speech recognition configured on the instance.
- A bot's voice now holds steady from one message to the next: an administrator gives it a reference recording to clone, rather than a description the speech model reinterpreted on every call. Asked what it sounds like, a bot now answers with a voice message.
- Voice messages no longer read stage directions like "laughter" out loud. Which cues a voice can perform is now a deployment setting, empty until one is known to work.
- In a conversation where a bot had written twice in a row, such as a scheduled follow-up after its own reply, it could mistake its second message for yours and answer its own question. Each message now says who sent it and why.

### Chat

- New messages animate into the conversation. Pick the style in the chat preferences: Slide, Pop, Fade, Bounce or None. The animation plays once per message and is disabled when your system asks for reduced motion.
- A message written on several lines with Shift+Enter now keeps its line breaks instead of collapsing into one paragraph. Assistant replies get the same treatment.
- Every group conversation now has a name of its own, and its avatar is built from that name rather than from the initials of whichever members happened to load first. The conversation list also refreshes faster.
- Deleting a message now really deletes it: its text, images, files and voice notes are removed, where they used to stay on disk and reachable by link.
- The emoji picker opens with the cursor in its search field, and hands focus back to the composer when it closes.
- Editing a message places the cursor at the end of the text, whether you start from the message menu or with the Up arrow.
- On a phone, opening Chat with no conversation selected shows the welcome screen and its "Start a conversation" button next to the rail, instead of an empty page. The composer's corners also follow your theme's button style.
- A long conversation list no longer pushes the message header and the composer off the bottom of the screen.
- Messages in a call room render as proper bubbles with avatars again.
- Searching messages by date, and the "today" shortcut, are faster in large conversations.

### Calendar

- Recurring events created elsewhere keep their exact rule. "Every second Tuesday of the month" or "repeat 10 times" used to be flattened to "monthly" or a date when synced in; the rule is now stored as sent, so it round-trips faithfully. The last occurrence of a series also no longer disappears from a view that starts part-way through it.
- The task and recurring icons sit on the line with the event title, at every display scaling.

### Interface

- Jump between apps from anywhere: the title of a module's sidebar now opens an "Apps" grid with a tile per module, unread counts, and a settings link. Alt+K opens it from the keyboard; arrows and letters move across the tiles.
- Pages no longer flicker while loading. Sidebars paint at their final width from the first frame, the chat list shows placeholder rows until it is ready, and the page title no longer jumps sideways on long pages.
- Whether a module's sidebar is collapsed now follows your account across browsers and devices, and Mail remembers it like the other modules.
- The Preferences panel in the Files, Calendar, Notes and Projects sidebars closes when you click its button a second time.
- The button that dismisses search results is now a cross, like every other close control, and rows in the compact search palette are evenly padded.
- The activity heatmap on a profile loads faster on busy accounts, and its tooltip no longer stays on screen after the pointer leaves.

## 0.38.0 - Sprints, Office & Voice

### Highlights

Projects grows up: work in sprints, group tasks under epics, break them into checklists, link what blocks what, and estimate the effort. Office documents now open and save straight in the browser, and the assistant finally does real research - it reads several pages to answer one question, searches with proper filters, opens PDFs and feeds, and can even reply out loud.

### Projects

- Sprints and a scrum board. A project can now run in iterations: plan a sprint from the backlog, start it, and the board shows only that sprint's work. Complete it and you choose what happens to the unfinished work - back to the backlog, or carried into another sprint where it resumes exactly where it stopped; closed sprints stay browsable as history. Creating and managing sprints happens right in the sprint switcher, and the new-sprint form arrives prefilled with the next name and sensible dates.
- Switch a project between kanban and scrum whenever you like, from the project settings, without losing tasks, columns, comments or history.
- Epics. Group tasks under a named, colored epic - it shows on board cards, backlog rows and hover cards, filters every task view, and project settings track how far each epic has progressed.
- Checklists on tasks. Break a task into checkable items with inline add, rename and drag-to-reorder; board cards show a done/total counter.
- Task links and dependencies. Link tasks as *blocks*, *duplicates* or *relates to*, each side showing its own perspective, and board cards flag a task as Blocked while something open still blocks it.
- Effort estimates, in the unit each project picks in its settings - story points or hours. Estimates show on cards, rows and the task panel, and each board column totals its own. Off by default until an admin picks a unit.
- File attachments on tasks. Upload a file or pull one in from your workspace, preview and download it - everyone who can open the task can see it. Attachments now belong to the task itself, so they no longer land in the uploader's private folder where nobody else could reach them.
- Watch a task to follow it, or mute one to stop hearing about it. Watchers also get notified when a task moves or is completed, which used to notify nobody. Commenting on a task or being assigned to it starts watching it automatically - switchable in your project preferences.
- Choose how loud projects are: in-app and push, in-app only, or nothing at all - set once for all projects, and overridable per project from the bell in its header.
- Being assigned a task now notifies you, and shows up in the project activity feed. Due-date reminders no longer repeat every day: you get one when a task falls due and one when it becomes overdue, in the morning of your own timezone rather than at a fixed server hour.
- Filtering, sorting and paging now happen on the server, so a filtered board, backlog or task list is fast, shareable by URL and survives a refresh.
- The filter bar is a single compact row - search, a Filters button with a count badge, and Clear - with all the pickers in a panel underneath. It no longer breaks into ragged lines when space runs short, stays open while you use it, and shows the assignees and labels you already picked as removable chips.
- Priority and status dropdowns are styled like the assignee and label pickers, with the priority badge's colors and the status color dot.
- New projects' default columns come with colors out of the box, and existing projects were backfilled - except columns you had renamed or colored yourself.
- The task panel is reordered around what a task is: status, priority and due date first, then assignees and labels, then description and checklist, then links, attachments and the discussion. Every section folds from its header, and empty ones start folded.

### Files

- Edit office documents in the browser. Word, Excel and PowerPoint files - and their OpenDocument equivalents - now open and save directly in the file viewer when your instance is set up with an editor. Without one, office files keep their download-only behavior.

### AI Assistants

- The assistant researches instead of glancing. It now chains several lookups to answer one question, building each on the last, instead of reading one page and concluding from it.
- It reads a page for your question rather than from the top: on a long spec, manual or thread it returns what the page says on the subject, grouped by section, with the page outline so it knows where to look next - and it can now continue past the point where a long page was cut instead of re-reading the beginning.
- PDFs and news feeds are readable too. A PDF comes back as text (and says so plainly when it is a scan with nothing to read), and a site's feed comes back as a dated list of what it published lately.
- Web search gained the filters it was missing: a time range, a category, how many results, a single-site scope, and several queries in one go. "What happened this week" now actually searches this week.
- Replies come back faster: lookups that cannot affect each other now run at the same time, so a turn that reads five pages costs the slowest one rather than all five added up. Generating several images at once got the same treatment.
- Follow-up questions no longer lose the thread. What a tool found used to be cut to a fragment before the next turn saw it; the most recent turn now comes back whole.
- The assistant can work on your projects: ask what is on your plate today, find tasks across boards, then create, move, reassign, reschedule or comment on them - always within what you yourself are allowed to see.
- Bots can speak. An assistant can now reply with a voice message - the same bubble and player a recorded one gets - and each bot has a recognizable voice of its own. Needs speech synthesis configured on the instance.
- An agent goal whose deadline has passed is now flagged as overdue and closed instead of checking in forever, and an assistant can see the goals it recently finished, so it stops re-opening them or talking about them as if they were still running.

### Chat

- The "AI is typing" bubble no longer stays stuck on screen after you leave the app and come back once the reply has landed.

### Sign-in

- Groups from your identity provider can be mirrored into the workspace at login, so a team arrives with the right access to shared folders, conversations and projects on its first sign-in. Off by default, with an optional allowlist of which groups to mirror.
- An account linked to single sign-on no longer keeps its old local password alive: it is disabled at linking, and accounts linked before this release were cleaned up too. To keep external clients working - and to finally give SSO accounts a way to mount their files - WebDAV now accepts a personal API token in place of the password.

### Interface

- Preferences and settings stop looking alike: every module's display preferences now open from a sliders icon labelled "Preferences", while the gear stays for real settings.
- Confirmation dialogs are consistent across the app, each with an icon matching what it does. Deleting several files at once now asks the same clear question as deleting one - it used to fall back to a generic blue "OK" dialog.
- Hovering someone's name, and not just their picture, opens their user card - everywhere, including a project's member list, where it did nothing at all.
- The user menu now links to the project's source code and to the bug report form, with the version you are running already filled in.

### API

- The calendar endpoints are flatter and match the rest of the API: `/api/v1/calendars`, `/api/v1/events`, `/api/v1/external-calendars` and `/api/v1/polls`. The chat gallery endpoint is now `/media`. The old paths are gone - scripts calling them need updating.
- The API reference is organized by module and sub-module throughout, so large modules are no longer one undifferentiated block of fifty operations.

### Fixes

- Emptying the trash now actually removes purged folders from disk. They used to be left behind and get resurrected on the next scan, group folders included.
- Typing `[[` in a note right as it opens no longer silently fails to bring up the link picker.
- The file browser toolbar no longer wraps onto two lines on a 1280px-wide screen.
- The Storage analysis dialog's close button sits in its corner again on mobile.

## 0.37.0 - Imports & Storage

### Highlights

Moving in just got easy: connect your old cloud and watch your files arrive, with live progress and a retry for anything that fails. Once they're in, the new storage analysis shows exactly where your space goes - largest files, duplicates and all - and uploads finally ask what to do when a file with the same name already exists.

### Imports

- Bring your files over from another cloud. The new Imports page connects to your Nextcloud or any WebDAV server, lets you pick what to import and where it should land, and shows the transfer progressing live. You can leave the page and come back at any point, stop a running import, and retry just the files that failed - a notification tells you when everything is done.

### Files

- See what takes up space. The new Storage view - from the sidebar, or "Analyze storage" on any folder - breaks usage down by file type and by sub-folder (each one drillable), lists your largest files, and groups duplicate files ranked by how much space they waste. At the top of your tree it also shows your quota and how much the trash holds, with an "Empty trash" shortcut right there.
- Duplicates are detected by their actual content, not just their name - two copies of the same file count as duplicates even after one was renamed.
- You decide what happens to a name clash. Uploading, copying or moving a file into a folder that already has one with the same name now asks: Replace, Keep both, or Skip. A new file preference lets you make that choice once for good, and the end-of-upload summary tells you what happened ("Uploaded 3 files, replaced 1, skipped 1"). Previously this failed with an unhelpful "Unknown error".
- The folder picker can now browse group folders, so you can save and move things directly into a shared space.

### Administration

- The admin area is now a real operations console: it opens on a system health dashboard showing what needs attention - sync errors, failed background work - with direct links to the affected items, common recovery gestures (resync an account, retry failed thumbnails) are one-click actions, and every list gained proper search and filters. All in a fresh new look.

### Fixes

- Collapsing or expanding the sidebar updates its icon immediately, and Files, Notes and Chat no longer flicker at page load.
- Icons that reflect a changing state now redraw the moment the state changes.
- The module tiles on the dashboard are properly centered.

## 0.36.0 - Threads, SSO & Notifications

### Highlights

Conversations stay readable: side discussions now live in threads, and you decide how loud each conversation gets. Sign in with your company account through OpenID Connect, get notified when important mail lands, and see how each project is progressing on its new Analytics page.

### Chat

- Threads. Replying to a message opens the discussion in a side panel instead of pushing it into the main conversation. The original message shows how many replies it has, and only the people who took part in a thread see it as unread - a long side discussion no longer marks the whole conversation unread for everyone. Prefer the old behavior? A preference puts replies back in the main flow.
- Per-conversation notification level. From the bell in the conversation header, choose to be notified for every message, only when you are mentioned, or never. A muted conversation still shows its new messages when you open it - it just stops interrupting you.
- Assistant replies now notify you like any other message, including as push notifications on your phone.
- Chat tells you when something fails: a denied microphone or camera permission, a call that is already full, a blocked pop-up, or a voice message that could not be sent now show a clear message.
- Opening one attachment right after another always shows the one you clicked last.

### AI Assistants

- Give an agent goal a full mission brief. Beyond the objective, you can now spell out what "done" looks like, the constraints to respect while working, and when the assistant should report back. Everything is editable in one dialog - objective, brief, schedule and the assistant's own working notes - so you can steer a goal that drifts without stopping it and starting over.

### Sign-in

- Single sign-on with OpenID Connect. Connect your instance to your identity provider (Keycloak, Authentik, Authelia, Google Workspace, Microsoft Entra ID...) and sign in with your company account. The account is created on first login, keeps its display name in sync with the provider, and password changes happen there rather than in the app. Username and password sign-in keeps working alongside.

### Mail

- Get notified when mail arrives. Choose in your mail preferences to be notified for every incoming message, only when the AI classifier applies a label you flagged as important (Urgent, by default), or never. Opening the message clears the notification.

### Notifications

- Dashboard badges you can actually clear. The number on each tile now counts your unread notifications for that module and goes down as you deal with them - open the task, read the email, look at today's events - instead of staying stuck all day. Badges also update live while the dashboard is open.
- Morning reminders. Each day you receive one notification listing your due and overdue tasks and one listing today's events. Dismiss them once you have seen them; they come back the next morning if a task is still due.
- Notifications from the same module no longer overwrite each other on screen: a second chat notification used to silently replace the first before you had a chance to see it.

### Projects

- Analytics page. Every project has a new Analytics view in its sidebar to follow how the work is going: a week-by-week chart of tasks created versus tasks completed over the last three months, headline numbers on throughput, and a breakdown of open work by column, by assignee and by priority. It is built from the history your projects already keep, so it works right away on existing projects.

### Notes

- Create a note on your phone with a floating "new note" button, like in mail and calendar.

### Interface

- Relative times read the same everywhere: `just now`, `5m ago`, `2h ago`, `3d ago`, then the date after a week - the conversation list, the notifications menu and comments used to each show a different wording for the same moment.
- Pop-up notifications inside the app now match the look of the rest of the interface.
- The menus in the conversation pane have a little more breathing room between rows.

## 0.35.0 - Voice, Agents & Tags

### Highlights

Chat gains a voice: record a message with one tap and play it right in the conversation. Assistants grow up too - they can now pursue long-running goals on their own, tell you live what they are working on, and search across your whole workspace instead of one module at a time. And web push notifications, which never actually reached a single device, finally do.

### Chat & Assistant

- Record and send voice messages: a microphone button in the composer captures your message, and audio plays inline in the bubble with its own player, on desktop and mobile alike.
- Bots can pursue autonomous goals. Give an assistant a mission spanning days or months - watch a topic, follow up on something, prepare a recurring digest - and it wakes up on its own to work on it, keeps its own notes, decides when to check in next, and stays quiet unless it has something genuinely worth telling you. Goals are created in conversation or from the Start AI Chat dialog, and managed from the chat info panel.
- The typing indicator now says what the assistant is doing while it works - searching the web, reading your calendar, generating an image - instead of an anonymous animated bubble for up to half a minute. In group conversations everyone sees it, not just whoever asked.
- Cancelling a bot response actually stops it. Until now the assistant kept working to the end behind the scenes, saving memories and generating images for an answer nobody would read.
- Reloading the page in the middle of a response no longer loses the thread: the conversation picks the response back up where it was.
- The assistant can search everything at once - files, mail, events, messages, tasks - and find a colleague from a partial name, so asking about a topic no longer takes it three guesses. It can also read back a conversation and summarize it when you ask what was decided.
- Image generation is retried when the service hiccups, instead of quietly returning fewer images than you asked for and never mentioning it.
- Assistant replies no longer leak the model's raw internal reasoning, nor stray `[image: ...]` markers, into the text you read.

### Files & Tags

- Tags are now part of the file browser: each file and folder shows its tags in both list and mosaic view, a context-menu entry assigns them, and a toolbar filter narrows the listing to a single tag.
- Tags and project labels look and behave the same everywhere, with a real color palette - two colors that used to render grey now show their actual color, and tag colors are consistent between notes, files and projects.
- Filtering in mosaic view works at last: search, type and favorites filters used to apply to the list view only.

### Comments & Mentions

- Mention people with `@` in file comments and task comments, exactly as in chat: an autocomplete suggests who can see the thread, the mention renders as a badge with the profile card, and the person is notified. Only the file's or project's actual audience can be mentioned.
- Mentions now work for usernames containing dots or hyphens - the `firstname.lastname` shape never produced a badge or a notification before.

### Mail

- Replies sent from the app now thread properly: recipients' clients group them under the original message, and conversations started from the app group in your own mailbox too.
- The copy of a sent message kept in Sent now records its Bcc recipients, so you can check afterwards who was blind-copied.

### Calendar

- Task deadlines appear on the calendar. Due dates from your projects show up alongside events as light all-day annotations, with a preview on hover and a click through to the task; a sidebar switch turns the overlay off.
- Multi-day all-day events cover every day they span - a two-day event used to be painted one day short.

### Dashboard

- A tile with a single pending item opens it directly: the unread conversation, the unread email, today's event, the overdue task. With several items pending it still takes you to the module.

### Projects

- A Help dialog, reachable from the sidebar or with the `?` key, covering views, task management, task references, members, settings and API access - like the other modules already had.

### Notifications

- Web push works. Notifications had never been delivered to a single device: they failed at signing time, before any request left the server. No configuration change is needed on existing instances.
- Push delivery is also more consistent: a mention is never swallowed by grouping, a push arriving while you are in the app is retried shortly after instead of dropped, a device unsubscribed server-side re-registers itself on the next load, and a transient failure no longer blocks the following notification.
- Notifications about the same thing group together instead of stacking, and clear on their own once you open what they were about. Read notifications are removed after 90 days; unread ones are kept.

### Fixes

- Going back on mobile no longer shows stale data: mail, files, calendar, notes and projects refresh when the page is restored from the browser's history.
- Chat notifications no longer repeat the author when the conversation is named after them - `Jarvis in Jarvis` is now just `Jarvis`.
- Dragging a folder onto the sidebar to pin it works again in Chrome, and reordering pinned folders shows the drag feedback it lost.
- The mobile chat composer is back to its normal proportions: the microphone and send button take turns instead of crowding the text field, and the bar no longer jumps while recording.

## 0.34.0 - Time Zones & AI Transparency

### Highlights

The whole app now runs on your time zone: pick it once in your settings and every date follows, from mail timestamps to recurring meetings that survive daylight saving changes. Meanwhile the assistant stops being a black box: each reply can show how it reasoned and which tools it used, and it finally sees the images it creates.

### Time Zones

- Choose your time zone in Settings > Appearance and every date and time in the app follows it: mail, chat, calendar, notes, dashboard, activity feeds. It is detected automatically on your first sign-in, and if your browser later reports a different zone (say, while traveling), a banner offers to update it instead of changing it behind your back.
- Day boundaries are now yours too: "today" sections, date separators, and the daily journal note follow your zone instead of the server's clock, so a note written at 11 pm no longer lands on tomorrow's page.
- Calendar events remember the time zone they were created in. A weekly 10:00 meeting stays at 10:00 through daylight saving changes, all-day events stay on their labeled day for every participant, and calendar import and export carry the zone information correctly.

### Chat & Assistant

- See how the assistant thinks: bot replies now carry a collapsible timeline showing the reasoning steps and each tool used along the way, with the full details one click away. Failed tool calls are shown too, so you can tell why the AI missed instead of guessing.
- Assistants that support vision now actually see the images they generate or edit: they can look at the result, refine it over several steps, and remember earlier images from the conversation.
- Conversations can now be linked to user groups. Everyone in the group joins the conversation automatically, and membership follows as people join or leave the group.
- Messages with several photos or videos display as a compact mosaic instead of a tall stack, and the attachment viewer browses all the conversation's media in order with previous/next controls.
- Regenerating a conversation title now shows a spinner and updates the title everywhere as soon as it is ready. Renames made by another member appear live as well.

### Photos & Media

- The image and video viewer, in files and in chat alike, gets a proper lightbox feel: navigation arrows overlaid on the edges of the picture, arrow-key support, and swipe gestures on touch screens.

### Projects

- A new All tasks view lists every task of a project in one flat list, whatever its status, with a status filter, complementing the board and the backlog.
- Personal project task references are now based on your username (for example PERSPC-42) instead of an arbitrary number, so a reference tells you at a glance whose project it belongs to. Existing personal projects were renumbered accordingly.

### Fixes

- An upload over WebDAV that fails midway no longer damages the file it was replacing: the previous content stays intact until the new version has fully arrived.
- Copying a folder over WebDAV no longer leaves stray duplicates of its contents at the top of your tree, and moving a folder onto a name that already exists no longer breaks the files inside it.
- The backlog toolbar no longer overflows the screen on phones and small tablets.

### Self-hosting

- The metrics endpoint used by monitoring tools now requires credentials (set METRICS_USER and METRICS_PASSWORD). Instances that do not configure them keep the endpoint closed instead of exposed.

## 0.33.0 - Projects & Tasks

### Highlights

Meet Projects: a full task management app with kanban boards, a backlog, task references, comments, and search, now available to everyone. Your dashboard also gains a My Tasks widget so your most urgent work greets you first thing.

### Projects

The Projects app is out of preview and available to everyone. Here is what it brings:

- **Board and backlog.** Each project has a kanban board and a hand-ordered backlog. Drag tasks between columns, reorder them freely, and give each task a priority, a due date, labels, and assignees.
- **Personal and shared projects.** Every user gets a personal project for their own tasks; shared projects are opened to individual members or to whole groups at once, with admin and member roles.
- **Task references.** Every task carries a short reference like PRJ-42, shown on cards, in the backlog, and in activity history. Typing it (or just the number) into search jumps straight to the task, and its link can be shared with anyone on the project.
- **Task detail panel.** Clicking a task opens a panel alongside the board: title, description (with Markdown), status, priority, due date, assignees, and labels are all edited in place, with the task's full activity history below. The panel has its own URL and plays nice with the back button.
- **Comments.** Each task has a comment thread; the task's creator, assignees, and previous commenters are notified of new replies and taken straight to the conversation.
- **Filters and bulk actions.** Search by text or filter by assignee, label, or priority, on the board and in the backlog alike. In the backlog, several tasks can be selected and sent to the board in one move.
- **Project overview.** A per-project home with task counts, members, labels, and a recent activity feed where each entry links to its task. Project activity also feeds into the dashboard and profile activity streams.
- **Project settings.** Admins manage everything from a dedicated page: add, rename, recolor, and reorder board columns, curate labels, handle members and roles, attach or detach groups, and archive or delete the project.
- **Tidy Done columns.** Each project decides how long completed tasks remain visible on the board, from one day to forever. Older ones leave the board but are not deleted: they still count in the overview and remain reachable through search and direct links.
- **Quick pickers.** Assignees and labels are picked through search-as-you-type fields with removable chips, and admins can create a new label on the fly right from the picker.
- **Search.** Projects and tasks appear in the global search, matching words from descriptions as well as titles.
- **At a glance.** The Projects tile on the home page shows a badge with your assigned tasks that are due today or overdue.

### Dashboard

- A new My Tasks widget lists your open assigned tasks with the most urgent first: overdue tasks lead, then closest due dates, with priority breaking ties. Each row opens the task directly. You can turn the widget off in your dashboard preferences.

### Chat & Assistant

- You can now regenerate the title of an assistant conversation if the automatic one missed the point.
- Images generated by the assistant now open properly in the image viewer, appear in the conversation's media gallery, and keep their real format instead of always being labeled PNG.

### Notes

- The sidebar folder tree now goes as deep as your folders do. Folders nested more than four levels down used to be flattened together; they now browse normally.

### Fixes

- The AI Memory section of a conversation's info panel now actually lists the memories instead of showing a count next to an empty list, and opening the panel from the sidebar menu loads every section reliably.
- Avatars are now properly centered in user lists and chips across the app (member pickers, user search, event guests, task assignees), whether the person has a profile picture or initials.

## 0.32.0 - Sync & Reliability

### Highlights

Background syncing got a lot lighter. Several mailboxes now refresh side by side instead of queueing behind each other, one slow account no longer holds up the rest, and the same sync never runs twice over the same data.

### Mail

- Mailboxes now refresh in parallel. If you have several accounts, new mail shows up sooner, and an account that is slow, unreachable, or misconfigured no longer delays every other account behind it.
- An account that is still syncing is no longer synced a second time on top of itself. A long pass (a first sync, or a very large mailbox) used to be restarted from the top while the first one was still working, which slowed the whole mailbox down for no benefit.

### Files

- Files added outside the app, over WebDAV or dropped straight into your folder on the server, now show up more reliably. The background scan that picks them up used to fall behind and pile up on itself on large libraries; it now keeps up.

### Fixes

- The recent activity feed on your dashboard and profile no longer lists entries, or filter tabs, from apps you do not have access to.

## 0.31.0 - Search Everywhere

### Highlights

One search, everywhere: mail, chat, and calendar now share the same smarter search, and chat messages finally show up in the global search.

### Search

- Mail search now understands what you mean: matching is accent-insensitive ("cafe" finds "café"), works on whole words, and the most relevant messages come first instead of a raw date-ordered dump. It also stays fast on very large mailboxes. The same smarter matching applies in the mail app's search box, the global search, and when you ask the assistant to find a message.
- You can now find chat messages from the global search: results show the conversation they belong to, and direct messages are labeled with the other person's name. Searching inside a conversation and asking the assistant to search your messages use the same improved matching, with results ranked by relevance and recency.
- Calendar search now looks beyond event titles: a word from an event's description or its location is enough to find it, in the global search and when asking the assistant.

### Profile & UI

- People without a profile picture now get initials on a color of their own instead of a uniform grey circle. Each person keeps the same color everywhere - chat, mail, calendar, member lists - so they become recognizable at a glance.

## 0.30.0 - File Tags & Performance

### Highlights

Tag your files straight from the properties panel, and feel the app get faster across the board: mail search, calendars with recurring events, chat, and the file browser all respond quicker. The note editor also loads reliably now, with no dependence on an external service.

### Files

- You can now see and edit a file's tags in the properties sidebar. Tags show as colored badges, and the same tag picker as in notes lets you add, remove, create, and recolor tags in place, for the files you own.
- The Recent view opens noticeably faster, even with a large file library.
- Context menus and action buttons appear faster, especially in group folders and the "Shared with me" view.
- The graph view (when showing everything you can see) and the activity feed load faster.

### Notes & Editor

- The Markdown editor now ships with the app instead of being fetched from an external service at load time. It opens reliably every time, even when that service is down or you are offline. This fixes the "Failed to load editor" errors some users hit in notes and the files Markdown viewer.

### Mail

- Searching your mail and the recipient autocomplete when composing are much faster, especially on large mailboxes.
- Mail syncing is lighter and quicker, most visibly on the first sync of an account and when many rules are active.

### Calendar

- Calendars with long-running recurring events (say, a daily meeting created years ago) display much faster. Month, week, and day views, the upcoming widget, and reminders no longer slow down as a series gets older.
- Event search and activity feeds are quicker, and the event popover opens snappier.

### Chat

- Sending or receiving a message now updates just that conversation in the sidebar instead of redrawing the whole list: less flicker, snappier feel.
- The media panel (photos, videos, and files shared in a conversation) opens faster in media-heavy conversations.

### Profile

- Your profile page and its activity heatmap load faster.

### Fixes

- The presence ring around avatars no longer disappears for users whose avatar image fails to load and falls back to initials.
- Removed doubled-up padding in the breadcrumb dropdown menu of the file browser.

## 0.29.0 - Video Calls & Smarter Assistant

### Highlights

Calls now carry video and screen sharing, and they recover on their own when the network hiccups. Your assistant can read your calendar, book events, and check the weather anywhere. Plus a tidier dashboard you control and settings that finally live where they belong.

### Chat

- Calls now do video. Turn your camera on or off at any point during a call.
- Share your screen with everyone on the call. When someone starts sharing, their screen automatically takes the spotlight.
- Click any participant to blow them up into a large view with everyone else in a thumbnail strip; click again to return to the equal grid.
- A new connection diagnostic button in the call bar runs an in-call check so you can pinpoint trouble without leaving the call.
- Calls now heal themselves. If your connection briefly drops (switching Wi-Fi, moving networks), the call reconnects within a few seconds instead of going silent until it times out.
- Starting a call at the exact same moment as someone else in the same conversation no longer errors out; you both land in the same call.

### Assistant

- Your assistant can now work with your calendar: list your calendars, tell you what is coming up, and create a new event from a plain request like "add lunch with Sam on Friday at noon".
- Ask your assistant about the weather anywhere. "What's the weather in Tokyo?" or "is it raining in Paris?" now returns temperature, feels-like, humidity, wind, and sky conditions for any city, region, or country.

### Dashboard & Settings

- You can now choose which apps show on your dashboard. Hidden apps disappear from the dashboard grid only; they stay reachable from the navigation bar, search, and their direct links.
- Settings moved closer to where you use them. The global Settings page now holds only app-wide options (Profile, Appearance, Security, API Tokens, Usage), while each app's own preferences (dashboard layout, chat call sounds, mailbox AI features) now open from a popover on that app's page. The former "Preferences" tab is now "Appearance".

### Fixes

- Presence rings around avatars no longer randomly disappear, including on bot avatars and in dynamically updated lists like chat members and mentions.
- Your own presence ring now updates instantly when you change your status from the navbar, instead of lagging behind.
- Evened out the spacing on the notes sidebar folder links.

## 0.28.0 - Voice Calls & Notes Graph

### Highlights

Talk instead of type: start an audio call right inside a conversation. Plus tag filtering and hover cards in the notes graph, per-account mail signatures, and a friendlier welcome tour.

### Chat

- Audio calls are here. Anyone in a direct message or small group can start a call from the call button; other members see a "Call in progress" banner and join when they want, and the call ends when the last person hangs up. Calls run in their own room that stays connected while you browse the rest of the app: the room shows a participants grid that re-tiles as people join, a "who is speaking" indicator, your own self-view, and a live call timer, and you can keep chatting in the same window. In-call you can mute, see who else is on (with a muted indicator), and leave. Short sound cues play on join, leave, and mute (on by default, with an opt-out in chat preferences), and the history records when a call started and how long it lasted.
- A "Test call connection" button in chat preferences runs a quick self-test (microphone, network, and a full loopback through the server) so you can confirm calls work before getting on one.
- A conversation now jumps to the top of the list as soon as you send a message in it.
- The user-search dropdown no longer gets clipped inside conversation dialogs.

### Notes

- The graph view can now be filtered by tag: a new Tags button keeps only the notes carrying the tags you pick, with a search box to narrow a long tag list. Edges to hidden notes drop away accordingly.
- Hovering a note - on a graph node or an internal `[[link]]` in the editor - now shows a mini-card with its title, tags, and first line, plus an Open button.
- The graph shows a loading spinner while it builds, and panning or zooming no longer snaps back to a centered view.

### Mail

- Each mail account can now have its own signature. Set it from the account menu; it is added automatically when you compose, reply, or forward, and swaps when you change the sender account.
- Picking a folder - whether moving a message or setting up a rule - now uses one consistent list that matches your sidebar's order, icons, and colors, instead of three different pickers.

### Onboarding

- The welcome tour is now interactive: it greets you by name, lets you click straight into a module, skip the tour, and move between steps with the arrow keys, with better screen-reader and reduced-motion support.

### Fixes

- When image generation or editing comes back empty, the assistant now reports the failure instead of claiming success.
- Guest chips in the event and poll dialogs no longer overflow: the avatar and remove button line up cleanly inside the pill.
- Squared the remaining round buttons across the chat composer, conversation list, settings, and file picker, so they match the square controls already beside them.

## 0.27.0 - Note Graph & Compact Views

### Highlights

See your notes as a connected graph, fit more into every list with the new compact views, and watch thumbnails appear the moment you upload.

### Notes

- New Graph view in the notes sidebar. It shows your notes as a network: each note is a node, each Markdown link from one note to another is a connection, and notes with no links still appear so nothing is hidden. You can switch between just your notes and everything you can see, search to highlight matching notes, and tell favorites, journal entries, and regular notes apart by color. Click a node to open the note.
- The sidebar's "All notes" shortcut is now "My Notes" and lists only the notes inside your Notes folder and its subfolders, leaving out your daily journal entries. Notes kept elsewhere are still reachable by browsing to their folder.
- New "Compact note list" toggle in the notes preferences: each row collapses to a single line (title and favorite star), roughly halving its height so more notes fit on screen. It applies instantly and is remembered across sessions.
- Editing a note no longer shows up twice in the activity feed, and notes are counted once again in the dashboard and profile stats.

### Files

- The file browser footer now adapts to what you are doing: it shows the combined size while you have files selected, switches to "N of M items" while a search or type filter is active, and otherwise shows the usual counts and total size. A new info button next to it opens the current folder's properties panel (click it again to close).
- New "Compact file list" toggle in the files preferences: the list view uses denser rows so more files fit on screen. It applies instantly, persists across sessions, and leaves the mosaic view unchanged.
- Image thumbnails now appear right after a file is uploaded or replaced, instead of waiting up to a few minutes for the periodic scan, and they are generated faster for large photos.
- Squared the remaining round buttons (the favorite star and the "more" menu) in both the list and mosaic folder views, so they match the square controls already beside them.
- Files extracted from a ZIP archive now show their real size. They were previously listed as 0 bytes (the file still opened fine, only the displayed size was wrong).

### Chat

- Quick reactions are now personal: the emoji bar in the message hover toolbar shows the reactions you have used most over the last month, topped up with the defaults so it always offers six. It updates as soon as you react.
- An emoji you have already reacted with now shows as selected in the hover toolbar, matching the reaction bubbles under the message.

### Mail

- You can now turn off AI auto-labeling for a specific folder from its right-click menu, while keeping event detection and your own rules running. Handy for folders where automatic labels are just noise.
- Fixed bcc recipients being dropped when saving a draft. They are now kept, so reopening the draft still shows everyone you addressed.

### Calendar

- The activity feed now shows when an event actually takes place, not just when it was added. All-day events show the date; timed events show the date and time.

### Modules

- Deactivated modules no longer appear as greyed-out tiles on the home page; they are simply left out.
- Modules under active development can now be marked as "preview" and shown only to a chosen audience (for example staff only), so a self-hosted instance can try new modules out without exposing them to everyone.

### Performance

- The app feels a bit snappier and uses less memory, a noticeable win on small self-hosted machines.

## 0.26.0 - Mail Rules & UI Polish

### Highlights

Run a mail rule against messages you already have, not just new arrivals, alongside a more consistent button style and a handful of fixes across mail, files, and chat.

### Mail

- Apply a rule to an existing folder, straight from the rules list. Until now rules only ran on newly arrived messages, so a rule you created after a message had arrived never touched it. Now you can run any rule against a folder's existing messages: a preview first shows how many would match, then you confirm to apply. Works even on a disabled rule, since you are triggering it on purpose.
- Editing a rule now shows the condition's real field and operator again. Reopening a saved rule could display the wrong values (falling back to "From / contains") even though the rule itself was unchanged; the editor now fills in the values you actually saved.

### Files & Notes

- Opening a file from the activity feed now lands in the folder where the file lives, with the viewer open, instead of dropping you at the files root.
- Fixed two Markdown viewer glitches: an empty popup that briefly flashed in the top-left corner when opening a note, and a stray background behind the scroll area.

### Chat

- Long answer options in an "ask user" prompt now wrap cleanly on narrow mobile screens instead of overflowing their button and pushing the check mark onto its own line.
- The desktop send button now lines up with the message input column.
- The attach-file menu stays on screen instead of being clipped at the edge.

### Profile & UI

- Squared the remaining round action buttons across the mail and notes sidebars, their list headers, the chat composer, and the chat message toolbar, so they match the square buttons already used next to them. Modal and toast close buttons get the same rounded-square treatment.

## 0.25.0 - Note Linking & Faster Dashboard

### Highlights

Notes can now link to each other Obsidian-style: type `[[` in the Markdown editor to find and insert a link to another note. The dashboard also feels noticeably faster, painting right away and streaming in your activity afterwards, along with a couple of fixes to note filing and global search.

### Notes

- Link your notes together by typing `[[` in the Markdown editor: a search box opens, you pick a note (with the mouse or the keyboard), and a link to it is inserted right where you are. Available in both the Notes and Files apps.

### Performance

- The dashboard home page appears immediately instead of waiting on the recent-activity feed. The page paints first, then the feed streams in with a loading skeleton; if it cannot load, a Retry button is shown instead of a blank card.
- The usage-stats panel (file counts and sizes, message and note counts, ...) on the dashboard and profile loads faster, and revisiting either page within a minute is near-instant.

### Fixes

- Short Markdown notes (for example, one that contains only a heading) are no longer misfiled as plain text. They show up in the notes browser and in Markdown-type searches again, and notes that had already slipped out are restored automatically.
- Clicking a file in the global search results now opens it directly in the viewer, instead of only taking you to its folder.

## 0.24.0 - Attachments & Smart Files type detection

### Highlights

Attach files you already have to chat messages and emails with no re-uploading, and let file types be detected from real content so everything opens in the right viewer even when the extension lies.

### Files & Sharing

- Attach workspace files to chat messages and emails directly: a new picker lets you browse folders, search, and select several files at once without re-uploading them. Attached files are copied, so they stay available even if you later delete the original.
- Right-click a .zip file and extract its contents into a folder of your choice.
- Smarter file type detection: types are now recognized from a file's actual content rather than just its name, so files open in the correct viewer and show the right icon even when the extension is wrong or missing. You can also search and filter files by type.
- File and folder lists now sort by name case-insensitively, so names order naturally instead of grouping all the capitalized ones first.

### Chat

- New compact mode, with independent toggles for the conversation list and the message view, set from a preferences popover in the sidebar. The compact list fits about 4-5 more conversations on screen, and both densities persist per user.
- AI bots can now offer clickable answer suggestions: when a bot asks a question with a few likely answers, it can present 2-6 buttons, and tapping one sends it as your reply. In group chats, everyone sees which option was chosen.
- Fixed minor visual glitches in the compact list: reply quotes now align with media embeds, and avatar status rings no longer overlap.

### Mail

- The single "Enable AI features" switch is now three independent toggles: automatic classification, event extraction, and on-demand actions (summarize, compose, reply). Turn on only the ones you want; your existing preference carries over until you change it.

### Command Palette

- New quick actions for notes, files, and the dashboard, reachable straight from the command palette.
- "Open today's journal" jumps to today's journal note, creating it if it does not exist yet.

### Fixes

- Fixed a security issue where specially crafted file names, titles, mail subjects, contact names, or AI summary content could run scripts in another person's browser when shown in global search results or AI summaries.
- "Open in Files" from a note (toolbar or right-click) now opens the note in the files viewer and lands in its folder, instead of dropping you at the files root. Clicking a file in the activity feed now opens it too.
- Short or extensionless Markdown notes now open in the Markdown viewer instead of the plain-text viewer or failing to open.

## 0.23.0 - Mail Rules & Faster Pages

### Highlights

Mail gains a full filters and rules engine: set conditions on incoming messages and automatically label, move, star, or delete them. The rest of the release is a broad round of performance work, from video playback and large folder downloads to image caching and first paint.

### Mail

- New filters and rules engine. Per-account rules with conditions on sender, recipient, subject, body, folder, attachments, star, and date; actions to mark read/unread, star/unstar, add or remove a label, move to a folder, or delete. AND/OR groups, regex matching, and a "stop processing more rules after this one" flag. Manage everything from a per-account dialog with reorder controls and an enable/disable toggle per rule.
- Right-click a message and pick "Create filter" to open a new rule pre-filled with that sender as the condition; tweak the action and save.
- Right-clicking a message from the "All inboxes" view now correctly shows the labels of that message's account; previously the labels submenu was empty.

### Calendar & AI

- Email-based event extraction now anchors relative dates ("next Friday", "tomorrow at 9", ...) on the date the message was sent, not on today. Old emails no longer produce calendar entries placed in the present.

### Files

- Video files now stream and seek inside the player: jumping ahead in a video no longer redownloads from the start. The same fast-seek support extends to attachments and shared-link previews.
- Bulk and full-folder ZIP downloads no longer load the whole archive in memory before sending. Multi-gigabyte folders now download with constant RAM, so large exports work on smaller deployments too.

### Performance

- First paint of every page is faster: Tailwind and DaisyUI are now bundled and served locally instead of pulled from a CDN, with only the classes actually used shipped to the browser.
- HTTP responses use a faster compression layer, so pages and API replies come down quicker across the board.
- Avatars and thumbnails are cached with stale-while-revalidate: revisits reuse the already-displayed image instantly while a fresh version loads in the background.
- Avatar images now lazy-load (only fetched when they scroll into view) and the Lucide icon library loads after the main content, so the initial page is lighter.

### Fixes

- Pages with a fixed-height navbar no longer scroll in the background when an inner panel scrolls: the page is locked at the html level so only the intended area moves.

## 0.22.0 - Calendar AI & Onboarding

### Highlights

AI bots now read confirmed bookings, meetings, and tickets straight out of your inbox and add them to your calendar, each with a short rationale and a confidence score. New users also get a guided welcome tour on their first sign-in.

### Calendar

- New AI-powered event extraction reads confirmed events (flights, meetings, restaurant bookings, medical appointments, concert tickets, ...) out of email threads and adds them to your calendar. Each suggested event carries a short reasoning line and a confidence score; vague proposals and marketing fluff are filtered out.
- Subscribed external calendars no longer re-write unchanged events on every sync, so refreshes complete faster and put less load on the server.

### Onboarding

- New users see a guided welcome tour the first time they log in, with quick walkthroughs of the core features. Existing users are not affected.

### AI Chat

- When a bot's first reply comes back empty and triggers an automatic retry, the retry no longer accidentally repeats earlier actions (saving a memory, sending a scheduled message, generating an image, ...). Each action now runs at most once per turn.
- Follow-up replies in a long chat come back faster: the stable part of the system prompt is now reused turn-over-turn instead of being reprocessed every time.

## 0.21.0 - Theme Picker & Reliability

### Highlights

The rebuilt theme picker keeps a separate light and dark theme, so the navbar sun/moon toggle swaps between your two favourites instead of resetting to the defaults, now with 26 themes to choose from.

### Themes

- The Preferences page now has two grids - one for your light theme and one for your dark theme - each with an "Active" badge marking the slot currently in use
- The navbar sun/moon toggle bounces between those two slots instead of resetting to plain light / dark, so picking Nord + Dracula (or any other pair) actually sticks across toggles
- Changing a slot in Preferences applies immediately, with no page refresh needed
- Expanded theme list, balanced at 13 light and 13 dark options: added Bumblebee, Retro, Valentine, Garden, Pastel and Lemonade on the light side, plus Synthwave, Halloween, Aqua, Black, Luxury, Business, Coffee and Dim on the dark side

### Fixes

- Self-hosted instances running on SQLite no longer hit intermittent "database is locked" errors when changing settings in quick succession (most visible when clicking through themes)
- Saving multiple preferences in a row is faster and consumes a single request instead of one per key

## 0.20.1 - Release Awareness

### Highlights

The "What's new" modal now opens by itself the first time you visit after a new release, and flags which versions you have already read.

### Changelog

- The "What's new" modal opens once automatically after every release that adds entries to the changelog
- The version sidebar inside the modal shows a coloured dot next to each release: highlighted when you have not seen it, muted once you have
- Scrolling past a version, or clicking it in the sidebar, flips its read indicator straight away

## 0.20.0 - PostgreSQL & Activity

### Highlights

PostgreSQL becomes a first-class database, with a tool to migrate an existing workspace off SQLite without losing data. Files also gain a per-file activity timeline, and several long-standing duplication bugs in calendar sync and scheduled messages are fixed.

### Database

- New `migrate_to_postgres` management command and step-by-step guide to move an existing workspace from SQLite to PostgreSQL with all data, history, and uploaded files intact
- PostgreSQL is now a supported and documented target for production deployments

### Files

- New activity timeline in the Properties panel shows every event for a file: who created it, who renamed it, who shared it, when it was moved, and more
- Right-click on a file inside a multi-selection now applies the chosen action (delete, cut, copy, download, favorite, pin) to the entire selection instead of just the file under the cursor
- Right-clicking a file that isn't part of the current selection collapses the selection to that file, matching standard file-manager behavior
- Properties sidebar no longer squeezes the page header off-screen on narrow viewports; it now slides over the file list as a full-coverage panel on mobile

### Calendar

- Subscribed external calendars no longer create duplicate events when two sync runs overlap

### AI Chat

- Scheduled assistant messages no longer get dispatched twice when more than one worker picks them up at the same moment

### Profile

- Tighter spacing and a cleaner activity heatmap layout on mobile

### Chat

- No more sidebar flicker on the first load on mobile

### Fixes

- Avatar uploads with unsupported or corrupted image data now return a clear error instead of a server crash
- URLs with malformed UUIDs return a clean 4xx error instead of a 500

## 0.19.0 - Stability & Polish

### Highlights

A reliability and polish release: mail is hardened against IMAP failures so moves, drafts, and accented folders all behave, file operations are safer, and pages load faster across the app.

### Mail

- Moving messages no longer risks losing mail when the IMAP server returns a failure mid-operation
- Saving a draft no longer risks overwriting the previous version on a partial IMAP failure
- Drafts deleted locally no longer reappear after a refresh when the IMAP delete fails
- Folders with accented characters now rename correctly instead of creating ghost folders
- Folder sync errors are now visible per-folder instead of being hidden when others succeed
- Zero-byte attachments are now preserved
- Unread counts on labels stay in sync after every batch action and folder mark-as-read
- Network errors during account or message actions no longer leave dialogs in a locked state
- Quick selection changes no longer briefly show the previous folder's messages or another contact's autocomplete results
- Trying to hide a special folder no longer leaves it half-renamed
- Saving a mail attachment to Files handles missing original blobs cleanly instead of returning a server error

### Files

- File locks behave correctly under concurrent acquire attempts
- Only the lock holder can release a file lock
- Copying files and folders is more memory-efficient and reliable for large content
- Copying or moving a file no longer briefly widens its access while the operation is in flight
- Moving a file or folder over WebDAV now relocates the underlying content alongside the metadata, instead of leaving the bytes at the old path
- Replacing an image's bytes through the API regenerates its thumbnail instead of serving the stale one
- Legacy root-level "Journal" folder is migrated correctly into the Notes hierarchy on first load, with no orphaned notes
- AI image edits with malformed input return a clear error instead of crashing the request

### Chat

- Direct messages and group conversations now share a single recency-sorted list in the sidebar
- Reactions, edits, link previews, pins, and read receipts no longer jump the message view to the top while you're scrolled up
- Switching conversations while messages are loading no longer briefly shows the previous conversation's messages
- @mention with no matches no longer swallows Enter when sending a message

### Dashboard

- Upcoming events widget now includes all-day events and events already in progress
- Upcoming events widget loads with a skeleton placeholder so the dashboard renders sooner
- Show or hide the upcoming events widget from your preferences

### Changelog page

- Redesigned with a vertical timeline and per-version titles
- Sticky version navigation on the side, with the active version highlighted as you scroll between sections

### Performance

- Faster listings and notification queries
- Smoother live updates with longer-lived connections and fewer reconnect blips
- Theme and timezone load with the page, removing the brief flash of the default theme on first paint
- Calendar, Files, and dashboard pages open faster on first load

### Security

- Malformed UUIDs in URL parameters now return a clean 4xx instead of a 500 error
- User-controlled values are sanitized before logging to prevent log injection
- File uploads use stricter file system permissions

## 0.18.0 - Performance & Reliability

### Highlights

Listings, sidebars, and notifications are noticeably faster and large WebDAV uploads hold up on slow networks, while new personal API tokens let you connect third-party apps and scripts to your workspace.

### Performance

- Faster conversation, folder, mail, and calendar listings across the app
- Quicker loading of pinned folders and favorites
- Faster delivery of chat notifications in busy conversations
- Snappier response on pages that read user settings

### API Tokens

- Generate personal API tokens to authenticate third-party apps and scripts against the workspace API, with dedicated login and logout endpoints

### WebDAV

- Large uploads now stream directly to storage, reducing memory pressure and improving reliability on slow networks
- Fixed a rare crash when a file was deleted during an active upload

### Chat

- Search filter in the conversation sidebar to quickly find conversations
- Smoother refreshes of the sidebar, read receipts, and list updates - interactions no longer reset state mid-action

### Files & Notes

- Rename and action buttons now match the backend rules - the UI only offers what will actually succeed
- Journal notes can no longer be renamed by mistake
- File name validation blocks invalid characters before save
- Properties panel, pinned folders, and group sidebar refresh without flicker

### Profile & UI

- Refresh button added to the profile activity feed
- Generic help dialog with collapsible sections for cleaner navigation

### Fixes

- Multi-step operations are now fully transactional, preventing rare partial updates
- User settings are no longer fetched for anonymous visitors

## 0.17.0 - Calendar Overhaul

### Highlights

The calendar gets infinite scroll and a smoother mobile experience, while WebDAV grows more reliable on Windows and under concurrent uploads.

### Calendar

- Infinite scroll across events - no more pagination arrows
- Sidebar collapse is more reliable, with a smoother mobile experience
- Improved hover interactions on both touch and non-touch devices
- Events from external feeds are no longer mistakenly attributed to your account
- Right-click context menu no longer flashes before appearing

### Notes

- New keyboard shortcuts, with an updated help dialog to browse them

### WebDAV

- Fixed large file uploads from Windows clients
- Uploading the same file concurrently no longer creates duplicates or corrupts data
- Upload coordination now works correctly across multi-worker deployments

### Fixes

- Activity events with no actor no longer break the activity feed

## 0.16.0 - Profile & Rich Media

### Highlights

**Profile customization** arrives with bio, role, and banner palette, and chat gains rich media: **link previews**, a **shared media gallery**, and AI-readable **video attachments**.

### Profile

- **Customize your profile** with a bio, role, and banner palette

### Chat & AI

- **Link previews** for URLs shared in messages
- **Shared media gallery** in the conversation info panel
- **Video attachments** with frame extraction for AI analysis
- Filter input in the AI chatbot picker dialog
- AI replies now have temporal awareness in conversation history

### Calendar

- Improved agenda view

### Notes

- "Move" and "Open in Files" actions in the note manager

### WebDAV

- **Storage quota tracking** showing used and available bytes

### Performance

- Faster page loads thanks to broader caching (views, files, chat responses)
- Quicker calendar recurrence handling
- Faster database queries on heavy pages

### Fixes

- Folder content table layout and text handling in list view
- WebDAV methods now route correctly on the root path
- Calendar details wrap text correctly for location and description
- Declined events no longer appear in the upcoming calendar view
- Activity feed no longer hides others' events when the actor is excluded

## 0.15.0 - External Calendars & Group Folders

### Highlights

**Subscribe to external calendars** (ICS) with automatic background sync, and share files across teams with new **group folders**.

### Calendar

- **Subscribe to external calendars** (ICS) with automatic background sync
- Action buttons on events from external calendars
- Recurring events from ICS now honor the repeat-count limit correctly

### Chat & AI

- **Rolling conversation summaries** keep AI context within limits while preserving long-running discussions
- AI tool call history now persists across sessions
- Empty AI summaries no longer break conversation updates

### Files

- **Group folders** - shared folder spaces with creation dialog and sidebar integration
- Destructive actions on root group folders are blocked
- Group folders and sidebar refresh automatically after changes

### Notes

- Default folder and journal folder selectable in preferences
- **Context menu** on notes with rename, delete, move, and more
- Create subfolders directly from the context menu
- Icons for sidebar sections (Quick Access, Tags, Folders, Groups)
- Help dialog with keyboard shortcut reference
- **Autosave** with save-status indicators in the Markdown editor

### Fixes

- Mobile back navigation in Mail and Notes
- Unread counts in unified inbox update correctly
- Un-favoriting a note keeps the selection consistent
- Smoother chat membership updates and read receipts

## 0.14.0 - Notes & Unified Inbox

### Highlights

**Notes**, a new Markdown note-taking app with tags, filters, and folder-tree organization, joins the workspace, alongside a **unified inbox** for mail and a workspace-wide **Favorites** view.

### New: Notes

Markdown-based note-taking app with rich organization features.

- Tag notes and track your activity
- Advanced filters and search with highlighted matches
- Context menu on folders and tags, including "hide from sidebar"
- Folder tree with expand/collapse in the sidebar
- Refresh button and action dialogs for note management

### Mail

- **Unified inbox** as the default landing page
- Customizable preferences: density, preview lines, and label visibility
- Improved mobile support and responsiveness

### Calendar

- New AI tool to check your availability
- Notifications only sent for future events
- Event comparisons now respect timezones correctly

### Dashboard

- Improved tab layout and responsiveness

### UI

- Dynamic quick actions and recent commands tracking
- **"Favorites" view** across all modules
- "Open in Files" option in context menu
- Selected folder/label reflected in the URL (for sharing and refresh)
- Mobile navigation with sidebar toggle
- Favorite toggle for images
- Responsive button sizing in note and message lists

### Fixes

- Poll icons update immediately after voting
- Fixed an SVG rendering infinite loop
- File size display handles invalid inputs gracefully
- Un-favoriting respects edit permissions
- Improved reconnection and error handling for live updates
- Markdown editor padding on smaller screens
- Changelog modal width on smaller screens

## 0.13.0 - File Sharing Links

### Highlights

**Share files with anyone** via password-protected, expiring links. Mail gets smarter - automatic detection of deleted or moved messages, and cleaner AI classification for sent and draft folders.

### Files

- **Shareable file links** with password protection and expiration dates

### AI & Bots

- More robust parsing of AI tool calls
- Image generation now handles a broader range of image-related requests

### Mail

- **Folder reconciliation** automatically detects deleted and moved messages
- Pending actions now skip inactive accounts
- AI classification skipped for sent and drafts folders

### UI

- Dark theme typography reads correctly in modals
- Message loading no longer interrupts auto-scroll
- Fixed stale messages briefly appearing when switching conversations

### Fixes

- Better IMAP flag sync with precise state diffs
- Fixed edge cases in IMAP folder synchronization
- Scheduled messages no longer post empty responses

## 0.12.0 - AI Search & PWA

### Highlights

AI gains **web search**, **scheduled messages**, and dedicated search across calendar, chat, mail, and files. Mail adds **AI-powered labels**, and the app becomes installable as a **PWA** with offline caching.

### AI & Bots

Enhanced AI capabilities with web search, scheduling, and improved tool handling.

- **Web search** and webpage reading
- **Scheduled messages** with timezone-aware delivery
- Dedicated search tools for calendar, chat, mail, and files
- AI **image editing** with multi-provider fallback
- Auto-retry for empty AI responses
- Prompt refinements: factual accuracy, natural tool use, memory integration

### Chat

- **Typing indicators** in real time
- Bot conversations get auto-generated titles
- Reliable reconnection when returning to the app on mobile
- Better rendering of AI-generated images

### Mail

- **Label management with AI-driven classification**
- Unread counts per label
- Activity tracking split: sent mail for the profile heatmap, received mail for the dashboard
- Reconnecting a disconnected OAuth2 account no longer creates duplicates
- When an OAuth2 token is revoked, the account deactivates and you get a notification
- Improved AI summary rendering and folder/label UI

### Dashboard & UI

- **"What's new" modal** accessible from the user menu
- Redesigned inline alerts with a subtle border style
- **PWA support** with offline caching and app icons
- Workspace usage stats with count-up animations and storage quota
- Improved search bar responsiveness
- Session expiry gracefully handled

### Users

- Timezone-aware scheduling and user settings

### Fixes

- Scheduled messages convert to UTC correctly
- AI badge layout handles multiple tools
- Clearer AI image edit error messages
- Duplicate files from trashed folders during sync
- Chat titles generate only after 2+ messages
- Calendar widget accent color consistency

## 0.11.0 - AI Bots Overhaul

### Highlights

A major **AI bots** overhaul: bots now remember context, mention users, search the workspace, and generate images, with fine-grained access controls. Chat also gains **drafts**, **@mentions**, and syntax highlighting.

### AI & Bots

AI tools ecosystem and bot management overhaul.

- **AI Memory** - bots remember context across sessions, with search and filter UI
- **Image generation and editing** tools for bots
- **Workspace search tool** - bots can query across all modules
- Dedicated Mail, Files, and Chat tools
- Message search and user info retrieval tools
- **Bot access controls** - public visibility settings and capability flags
- Customize bot avatars and appearance
- Personalized system prompt with the bot's name in context
- Configurable timeout, retry options, and context size

### Chat

- **Drafts** saved and restored per conversation
- **@mentions** with notifications
- Syntax highlighting and richer Markdown rendering
- **Clear Conversation** feature
- Delete bot messages with proper UI handling
- Custom bot avatars in chat UI
- Redesigned input bar for mobile and desktop
- Faster unread count updates (every 5 seconds)

### Dashboard & UI

- **Personalized greeting** with a dynamic weather widget
- User profile with activity feed, stats, and a contribution heatmap
- **Upcoming events** dashboard widget
- Custom error pages (400, 403, 404, 500)
- "Superuser" label replaced with a cleaner "Admin" badge
- Navbar alignment and responsiveness improvements

### Fixes

- Calendar icons refresh correctly after polls update
- Greeting falls back to username when first name is empty

## 0.10.0 - AI Assistant

### Highlights

**AI Assistant** lands across Chat and Mail - bots respond in conversations (text and images), summarize emails, and help you compose replies. Mail adds **OAuth2 authentication** for providers like Gmail and Microsoft.

### New: AI Assistant

AI-powered assistant integrated across Chat and Mail modules.

- Configurable AI bots with a picker modal and per-conversation assignment
- **Chat AI** - bots respond in conversations with text and image attachments
- **Mail AI** - email summaries with a dismiss option, preserving formatting
- **Mail AI** - reply assistance using your sender identity for tone
- Editor task type with attachment viewer for AI-generated content
- Bots show presence status

### Mail

- **OAuth2 authentication** for mail accounts
- Hidden folders support
- Folder tags displayed in search results

### Chat

- **Push notifications** for new messages
- Mark-as-read clears chat notification badges

### Search

- Tags support in search results

### Calendar

- Document title reflects the currently open poll

### Admin

- Admin interfaces for AI, notifications, and user settings

### Fixes

- Presence indicators disabled in dialog avatars
- Visual refresh for the mail account menu

## 0.9.0 - Polls & File Locking

### Highlights

**Calendar polls** let you schedule events democratically: propose time slots, invite guests (even without an account), collect votes, and pick the winner. Chat adds an **emoji picker**, and **file locking** prevents concurrent editing conflicts.

### Calendar

- **Poll scheduling** - create polls with time slots, invite guests via shareable link, collect votes, pick the final slot
- Edit polls by adding or removing slots; redesigned poll list with search and filters
- Optional notifications when guests vote on your polls
- **iCalendar email integration** - incoming `.ics` attachments are processed and replies sent automatically
- Event-specific URLs in notifications for direct navigation
- Pending actions now include events until end of day
- Invitation calendar name updates when your account display name changes

### Chat

- **Emoji picker** for messages and reactions
- Messages appear immediately with a loading animation - no waiting for the server
- Smoother scroll handling and delayed image loading
- Read receipt dropdown position corrected

### Files

- **File locking** with lock/unlock UI and API to prevent concurrent editing conflicts
- Real-time file event notifications (edits, lock releases)

### Notifications

- **Web Push** support

### Dashboard

- App grid with pending action badges (unread counts per module)
- **Command palette** with registration and search

### Performance

- Faster real-time event delivery thanks to push-based notifications
- Quicker event and poll loading

### Fixes

- Mail unread counts stay in sync with optimistic UI updates

## 0.8.0 - Replies & Read Receipts

### Highlights

Chat gets **message replies** with quoted preview and click-to-scroll, plus **read receipts** with detail popovers. File and calendar activity now produce dedicated notifications.

### Chat

- **Reply to messages** with a quoted preview - click the quote to scroll to the original
- **Read receipts** with double-check indicators, per-group read count, and a detail popover
- Message timestamps moved to the group footer alongside read receipts

### Notifications

- **File activity notifications** - edits, shares, permission changes, deletions, and comments
- **Calendar event notifications** - invites, updates, cancellations, and RSVP responses
- Notification URLs and click handling now work reliably

## 0.7.0 - Notifications & Presence

### Highlights

A real-time **notification system** lands with its own UI panel. User **presence tracking** (online, away, busy, invisible) shows you who's around, with DM shortcuts from profiles and user cards.

### Notifications

- **Notification system** with a dedicated UI panel and real-time delivery

### Users

- **Presence tracking** - online, away, offline detection
- **Manual status** - online, away, busy, invisible
- User card popover with real-time status updates
- **DM shortcut** from user profiles and user cards
- Logging out immediately marks you as offline

### Chat

- Faster conversation list thanks to cached unread counts
- Older messages show the year for clarity

### UI

- Timestamps render in your local timezone across the app
- Folder content timestamps follow the same rule
- Fixed horizontal overflow in the message container
- App shortcuts no longer conflict with browser shortcuts
- Navbar cleanup: removed unused entries

## 0.6.0 - Mail & Recurring Events

### Highlights

**Mail**, a new IMAP/SMTP client with account auto-discovery, drafts, and drag-and-drop folders, joins the workspace, and the calendar gains **recurring events** with scope-aware editing.

### New module: Mail

IMAP/SMTP mail client integrated into the workspace.

- Account setup with **auto-discovery** of IMAP/SMTP settings
- Compose dialog with reply/forward detection, drafts, and attachments
- **Hierarchical folder tree** with subfolders, move, and drag-and-drop
- Customize folder icons and colors
- Filter messages by search, unread, starred, or attachments
- Drag-and-drop or context menu to move messages
- Contact autocomplete with popover cards
- **"Save to Files"** - save mail attachments directly to the file browser
- Sent mail properly stored on the server (IMAP APPEND)
- Syncing indicators, loading spinners, and empty states throughout
- Context menu on messages with action shortcuts
- Selected message reflected in the URL for sharing
- Help dialog with shortcuts and features
- Edit mail account settings from a dialog

### Calendar

- **Recurring events** with scope-aware edit and delete (this one, this and future, all)

### Chat

- **Pin messages** in conversations
- Conversation descriptions
- Search filters for messages

### Dashboard

- Conversation and event insights widgets

### Files

- **Upload progress tracking** with redesigned toast notifications
- Folder picker component for file selection
- Loading states for file actions and empty trash

### UI

- Loading skeletons for dashboard content
- Search results now show dates
- Fixed text overflow in dialog messages

### Infrastructure

- **Kubernetes deployment manifests** with health probes (liveness, readiness, startup)
- **Celery task queue** for background processing, with Redis fallback

## 0.5.0 - Agenda & Attachments

### Highlights

The calendar introduces an **Agenda view**, chat now supports **attachments** you can save straight to Files, and files get a **comments** system.

### Calendar

- **Agenda view** - chronological list of events across your calendars
- Event context menu with quick actions (edit, delete, duplicate)
- Show or hide declined events
- Smoother loading of the event detail panel
- Fixed all-day event formatting during event creation

### Chat

- **Message attachments** - upload and attach files to messages
- **"Save to Files"** - save chat attachments directly to your file browser

### Files

- **Comments on files** - add, edit, and delete
- Refreshed properties panel

### Users

- User mini profile popover when hovering avatars

### Infrastructure

- **Docker images** now published on GHCR for each `main` push and tag

## 0.4.0 - Chat, Calendar & Sharing

### Highlights

Two major new modules land: **Chat** (real-time messaging with direct and group conversations, reactions, Markdown, search) and **Calendar** (month/week/day views, multiple calendars, guest invitations). Files gains **sharing with granular permissions**, thumbnails, and a mosaic view.

### New module: Chat

Real-time messaging system with direct and group conversations.

- **Direct messages and group chats** with real-time delivery
- Grouped message display with **emoji reactions**
- Message editing, deletion, and Markdown formatting (bold, italic, code, strikethrough)
- **Conversation search** with keyboard navigation across message history
- Group avatars with image cropping
- Member management: add, remove, context menu actions
- Conversation info panel with stats (Alt+I)
- **Pinned conversations** with drag-and-drop reordering
- Collapsible sidebar with unread badges
- Keyboard shortcuts: Enter to send, ↑ to edit last message, Ctrl+B/I/E for formatting, Alt+N for new conversation, Ctrl+F for search
- Help dialog with full shortcut reference

### New module: Calendar

Full-featured calendar with multiple views and event management.

- **Month, week, and day views**
- **Multiple calendars** with color coding and visibility toggles
- Event creation with date/time pickers, location, and description
- All-day and timed events with quick duration shortcuts (30m, 1h, 2h...)
- **Guest invitations** with accept/decline workflow
- Right-side detail panel for event viewing
- Calendar preferences (default view, first day of week, time format, week numbers)
- View, date, and selected event reflected in the URL (for sharing and refresh)
- Keyboard shortcuts: ← → for navigation, M/W/D for views, T for today, N for new event
- Help dialog with shortcut reference

### Files

- **File sharing** with granular permissions and a share management UI
- Thumbnail generation for images and SVG files
- **Mosaic/grid view** with an adjustable tile size
- File viewer modal navigation (previous/next)
- Extensible action system for files
- Pinned folder context menu enhancements

### Users

- **Avatar upload** with image cropping
- User settings page with profile enhancements

### UI

- New prompt dialogs with icons and customizable input sizes
- New user selector with avatars, search-as-you-type, and keyboard navigation
- Shared dialog utilities: confirm, prompt, message, error - with icons

### Infrastructure

- **Trash auto-purge** - trashed items are now periodically cleaned up

## 0.3.0 - Folder ZIP Downloads

### Highlights

Folders can now be **downloaded as ZIP archives**. A new "Download as ZIP" option appears in folder context menus, and the download endpoint transparently handles both files and folders.

### Files

- **Download folders as ZIP archives** - new "Download as ZIP" context menu option
- The download endpoint now handles both files and folders

## 0.2.0 - PostgreSQL Support

### Highlights

**PostgreSQL support** - the workspace can now run against PostgreSQL as well as SQLite. Monaco editor's base theme is now in sync with the workspace theme.

### Infrastructure

- **PostgreSQL support** for production deployments

### UI

- Monaco editor base theme syncs with the workspace theme

## 0.1.0 - Initial Release

### Highlights

Initial public release of the workspace. A **file browser** with built-in editors and viewers, **WebDAV integration**, a unified dashboard, and per-user settings.

### File Browser

- Navigation with breadcrumbs and keyboard shortcuts
- Drag & drop upload, favorites, trash, and bulk actions

### Editors & Viewers

- **Monaco Editor** for text and code files with a full toolbar and persisted preferences
- **Milkdown Crepe** WYSIWYG for Markdown with slash commands
- Image, PDF, and media viewers

### Workspace

- Dashboard, responsive sidebar, unified search, and help modal
- Modular architecture with dynamic module management

### Infrastructure

- **WebDAV integration** with authentication
- Per-user settings with theme selection
