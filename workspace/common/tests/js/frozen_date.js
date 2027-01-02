'use strict';

// A Date whose present is the instant *iso*, whatever the day the tests run.
function frozenDate(iso) {
  return class extends Date {
    constructor(...args) { super(...(args.length ? args : [iso])); }
    static now() { return Date.parse(iso); }
  };
}

module.exports = { frozenDate };
