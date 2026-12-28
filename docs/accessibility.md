# Keyboard and accessibility

LogShed is made to work from the keyboard as well as with a mouse or on a phone. This page lists the shortcuts, what is in place for screen readers and zoom, and what is not covered yet.

## Keyboard shortcuts in the Console

| Key | What it does |
|---|---|
| **/** | Goes to the search box, unless you are typing in a field or a dialog is open |
| **Up**, **Down** | Move from log to log |
| **Page Up**, **Page Down** | Move by about a screenful |
| **Home**, **End** | Go to the first or last loaded log |
| **Enter** | Opens the log |
| **Space** | Selects the log, or clears it |
| **Shift+Space** | Selects every log from the last one you selected or cleared; on a selected log, it clears them |
| **Esc** | Closes an open dialog or drawer, or clears the selection |

The keys that move, open and select work when the log list has the focus. To get there, press Tab when the page opens and choose **Skip to log list**. Moving through the logs pauses auto-scroll, so new logs do not move the one you are on.

The `?` in the search box lists the same shortcuts, beside the [search syntax](search.md#use-the-search-box).

## The rest of LogShed

- **Dialogs** keep the focus inside. Esc closes only the one on top, and the focus goes back to where you were. The dialog that shows a new API token ignores Esc, because the token cannot be shown again.
- **Column widths** in the Console: Tab to the edge of a heading, then press Left or Right. Enter restores the default width.
- **Rule order:** every rule has **Move up** and **Move down** buttons, so you do not have to drag it.

## Screen readers

Every page has a main heading and landmarks, and form fields and buttons have names. Each log in the Console reads as one item. To explain a log with AI, open it and use the button in its details, because the icon in the list is for the mouse only.

## Display

- **Theme:** choose dark, light or the same as your device under **Settings > Application > Appearance**.
- **Zoom:** you can pinch to zoom on phones and tablets.

## How it is checked

Automated checks with [axe](https://github.com/dequelabs/axe-core) run on the main pages at phone, tablet and desktop widths, and a separate check goes through the Console and its dialogs with the keyboard only. Automated checks find only some problems, and LogShed does not claim to meet a standard such as WCAG.

## Known limits

- LogShed has not had a full test with a screen reader such as NVDA or VoiceOver.
- Most animations still play when your device is set to reduce motion.
- The bars of the log volume chart cannot be reached from the keyboard, and a screen reader gets a summary of the chart. Use the **Time** filter to look at a shorter period.

## Report a problem

If something does not work with your keyboard, screen reader or display settings, [open an issue](https://github.com/logshed/logshed/issues). Say which page it is on, and which browser and assistive technology you use.
