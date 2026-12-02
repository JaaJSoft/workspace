'use strict';

// Answers of the files API, as fetch hands them to the scripts under test,
// and what base.html loads to read a refused one.

// One page of a list: a bare array, and the header saying whether another
// page follows it.
function listPage(rows, hasMore = false) {
  return {
    ok: true,
    status: 200,
    headers: { get: (name) => (name.toLowerCase() === 'x-has-more' ? String(hasMore) : null) },
    json: async () => rows,
  };
}

// Any other answer: a status and a JSON body.
function reply(status, body) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: () => null },
    json: async () => body,
  };
}

// uuid.js first: the reader counts the rows a batch names as gone by their uuid.
const API_ERROR_SCRIPTS = [
  'workspace/common/static/ui/js/uuid.js',
  'workspace/common/static/ui/js/api_errors.js',
];

module.exports = { API_ERROR_SCRIPTS, listPage, reply };
