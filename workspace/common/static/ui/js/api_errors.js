// What a refused API request says to the person who sent it.
//
// DRF answers {"detail": "..."} for the request as a whole and
// {"<field>": ["..."]} for a value it refused, nested under a list index or a
// sub-object for nested data. A request naming rows that are gone refuses the
// list that named them (`uuids` for a batch) with one message per row, each
// naming a uuid nobody can read: those are counted instead of shown.

(function () {
  function apiErrorMessage(body, fallback = gettext('Something went wrong')) {
    if (!body || typeof body !== 'object') return fallback;
    if (typeof body.detail === 'string' && body.detail) return body.detail;
    const gone = goneRowCount(body);
    if (gone) {
      return interpolate(
        ngettext(
          '%(count)s item no longer exists or is out of your reach.',
          '%(count)s items no longer exist or are out of your reach.',
          gone,
        ),
        { count: gone },
        true,
      );
    }
    return firstErrorMessage(body) || fallback;
  }

  // The same, read from a refused fetch Response; a body that is not JSON
  // says nothing, and neither does a request that got no response (null).
  async function apiErrorFrom(response, fallback) {
    const body = response ? await response.json().catch(() => null) : null;
    return apiErrorMessage(body, fallback);
  }

  // The rows named gone by the first list of the body that names any.
  function goneRowCount(body) {
    if (typeof window.isValidUuid !== 'function') return 0;
    for (const messages of Object.values(body)) {
      if (!Array.isArray(messages)) continue;
      const gone = messages.filter(namesRow).length;
      if (gone) return gone;
    }
    return 0;
  }

  function namesRow(message) {
    return typeof message === 'string'
      && message.split(/\s+/).some((word) => window.isValidUuid(word.replace(/^["'«]+|["'»:,.]+$/g, '')));
  }

  function firstErrorMessage(value) {
    if (typeof value === 'string') return value;
    if (Array.isArray(value)) {
      for (const item of value) {
        const message = firstErrorMessage(item);
        if (message) return message;
      }
      return '';
    }
    if (value && typeof value === 'object') {
      const keys = Object.keys(value);
      // What refuses the values together comes before what refuses one of them.
      keys.sort((a, b) => (b === 'non_field_errors') - (a === 'non_field_errors'));
      for (const key of keys) {
        const message = firstErrorMessage(value[key]);
        if (message) return message;
      }
    }
    return '';
  }

  window.apiErrorMessage = apiErrorMessage;
  window.apiErrorFrom = apiErrorFrom;
})();
