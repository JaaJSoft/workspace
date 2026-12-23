/**
 * The dashboard's greeting for the current hour in the user's timezone.
 *
 * `sentences` holds one translated sentence per part of the day (`night`,
 * `morning`, `afternoon`, `evening`), each with a `%(name)s` placeholder.
 */
window.dashboardGreeting = function dashboardGreeting(sentences, name) {
  // Some engines write midnight as 24 with `hour12: false`.
  const hour = parseInt(new Intl.DateTimeFormat('en-US', {
    timeZone: window.getUserTimeZone(),
    hour: 'numeric',
    hour12: false,
  }).format(new Date()), 10) % 24;
  const sentence = hour < 5 ? sentences.night :
    hour < 12 ? sentences.morning :
    hour < 18 ? sentences.afternoon :
    sentences.evening;
  return interpolate(sentence, { name: name }, true);
};
