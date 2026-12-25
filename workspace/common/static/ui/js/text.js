// Text without accents and case, so a query typed without accents finds the
// accented text: the client twin of fold_text (common/text.py), held to the
// same examples by common/tests/fold_text_examples.json. JS has no casefold;
// upper then lower gets close, with two gaps casefold does not have: "ẞ" comes
// back as "ß" where "ß" gives "ss", and a sigma ending a word comes back as
// "ς" where casefold writes "σ". Either way a query typed in the other form,
// or cut at the sigma, would miss the name.
function foldText(text) {
  return (text || '')
    .normalize('NFKD')
    .replace(/\p{Mn}/gu, '')
    .toUpperCase()
    .toLowerCase()
    .replaceAll('ß', 'ss')
    .replaceAll('ς', 'σ');
}

// What is typed of the @mention `text` ends on, '' right after the '@', or null
// when it ends on none. A mention starts at the beginning of the text or after
// whitespace, and spans Django's username charset, so typing a dotted name
// keeps filtering.
function mentionBeingTyped(text) {
  const match = text.match(/(?:^|\s)@([\w.@+-]*)$/);
  return match ? match[1] : null;
}
