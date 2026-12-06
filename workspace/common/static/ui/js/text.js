// Text without accents and case, so a query typed without accents finds the
// accented text: the client twin of fold_text (common/text.py), held to the
// same examples by common/tests/fold_text_examples.json. JS has no casefold;
// upper then lower gets there for what it changes ("ß" gives "ss").
function foldText(text) {
  return (text || '')
    .normalize('NFKD')
    .replace(/\p{Mn}/gu, '')
    .toUpperCase()
    .toLowerCase();
}
