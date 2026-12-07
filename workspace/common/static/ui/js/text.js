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
    .replace(/ß/g, 'ss')
    .replace(/ς/g, 'σ');
}
