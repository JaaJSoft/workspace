/**
 * Upload queue of the Files page, published as the `uploads` Alpine store
 * and drawn by files/ui/partials/operations_panel.html.
 *
 *   Alpine.store('uploads').add([{ file, folderId, onConflict }, ...]);
 *
 * Each entry keeps the folder it was dropped into, so navigating while the
 * queue drains never redirects the rest of it. Adding files while others go
 * up appends to the same queue.
 *
 * Up to MAX_IN_FLIGHT files go up at once, which hides the round trip and
 * the server's fixed cost per file behind the other transfers. Two of them
 * racing for one free name is safe: the server reserves the name in the
 * database before the bytes move, and the loser gets what its onConflict
 * asks for - the next free name, the winner's content replaced, or the
 * usual refusal, shown here as skipped.
 *
 * Large files go up in chunks through an upload session (sendFileUpload
 * picks), which retries a failed chunk on its own and resumes from what the
 * server holds; the queue only sees a request that takes longer. A request
 * whose bytes stop going up without it failing is cut after a minute and
 * counts as a lost connection.
 *
 * A phone suspends a page it no longer shows and drops its connections, so
 * the queue holds a screen wake lock while it transfers (the screen locking
 * is what sends the page to the background most often), and *wake()* - run
 * when the page is shown again or the network comes back - cuts short the
 * waits of the chunked uploads and starts again the files that failed on the
 * network.
 *
 * `uploaded-files-changed` is dispatched on window, with the uuids in its
 * detail, each time a file lands on the server and when duplicates are
 * discarded, so a listing places those rows while the rest goes up.
 * `uploads-changed` is dispatched once the queue drains with new files on
 * the server, and after a discarded duplicate.
 */
// Three, not six: an HTTP/1.1 deployment gets six connections per host, and
// the server-sent events stream already holds one.
const MAX_IN_FLIGHT = 3;

// From this size on a file goes up in chunks. Below it a cut costs little to
// send again, and one request is cheaper than three.
const RESUMABLE_THRESHOLD = 50 * 1024 * 1024;

// Waits between attempts at one step of a chunked upload: about two minutes
// in all, which outlasts a network switch or a laptop waking up.
const RETRY_DELAYS = [1000, 2000, 4000, 8000, 15000, 30000, 30000, 30000];

// A connection that dies without the browser noticing (a network switch, a
// NAT mapping dropped by a carrier) or a proxy that stops reading fails no
// request: TCP keeps it open for as long as the far end acknowledges, which
// can be forever. Progress events come every ~50 ms while bytes move, so a
// request this long without one is dead, not slow.
window.UPLOAD_STALL_TIMEOUT = 60 * 1000;

window.createUploadQueue = function createUploadQueue({
  send, discard, notify, confirm, release = () => {}, duplicates = async () => [],
}) {
  // Kept out of the reactive store: Alpine would proxy them, and an XHR
  // method called through a proxy throws "Illegal invocation".
  const files = new Map();
  const inFlight = new Map();
  let nextId = 1;
  let changedSinceIdle = false;

  const PENDING = ['queued', 'uploading'];

  return {
    items: [],
    paused: false,
    expanded: true,

    // What the panel lists: rows that need the user first, then the rest in
    // the order they were added.
    get rows() {
      const needsUser = (item) => item.status === 'failed' || item.duplicates.length > 0;
      return [...this.items.filter(needsUser), ...this.items.filter((item) => !needsUser(item))];
    },

    get pendingCount() {
      return this.items.filter((item) => PENDING.includes(item.status)).length;
    },

    get failedCount() {
      return this.items.filter((item) => item.status === 'failed').length;
    },

    // Whether bytes are going up, or will as soon as a slot frees up: what
    // keeps the screen awake.
    get transferring() {
      return this.items.some((item) => item.status === 'uploading' || (item.status === 'queued' && !this.paused));
    },

    // Bytes of everything that is, or will be, on the server.
    get progress() {
      let loaded = 0;
      let total = 0;
      for (const item of this.items) {
        if (!PENDING.includes(item.status) && item.status !== 'done') continue;
        total += item.size;
        loaded += item.status === 'done' ? item.size : item.loaded;
      }
      return { loaded, total, percent: total ? Math.floor((loaded / total) * 100) : 100 };
    },

    get title() {
      const pending = this.pendingCount;
      if (pending && this.paused) {
        const uploading = this.items.filter((item) => item.status === 'uploading').length;
        if (uploading > 1) {
          return interpolate(
            ngettext('Pausing after the %(count)s file in flight', 'Pausing after the %(count)s files in flight', uploading),
            { count: uploading },
            true
          );
        }
        if (uploading) return gettext('Pausing after the current file');
        return interpolate(ngettext('Paused - %(count)s file left', 'Paused - %(count)s files left', pending), { count: pending }, true);
      }
      if (pending) {
        return interpolate(ngettext('Uploading %(count)s file', 'Uploading %(count)s files', pending), { count: pending }, true);
      }
      const count = (status) => this.items.filter((item) => item.status === status).length;
      const parts = [];
      const uploaded = count('done') + count('discarded');
      const failed = count('failed');
      const skipped = count('skipped');
      const cancelled = count('cancelled');
      if (uploaded) parts.push(interpolate(ngettext('%(count)s uploaded', '%(count)s uploaded', uploaded), { count: uploaded }, true));
      if (failed) parts.push(interpolate(ngettext('%(count)s failed', '%(count)s failed', failed), { count: failed }, true));
      if (skipped) parts.push(interpolate(ngettext('%(count)s skipped', '%(count)s skipped', skipped), { count: skipped }, true));
      if (cancelled) {
        parts.push(interpolate(ngettext('%(count)s cancelled', '%(count)s cancelled', cancelled), { count: cancelled }, true));
      }
      const text = parts.join(', ');
      return text.charAt(0).toUpperCase() + text.slice(1);
    },

    add(entries) {
      // A pause holds the files it stopped; with none left it has nothing to hold.
      if (!this.pendingCount) this.paused = false;
      for (const { file, folderId, onConflict } of entries) {
        const id = nextId++;
        const skipped = onConflict === 'skip';
        if (!skipped) files.set(id, file);
        this.items.push({
          id,
          name: file.name,
          size: file.size,
          folderId: folderId || null,
          onConflict: skipped ? null : onConflict || null,
          status: skipped ? 'skipped' : 'queued',
          loaded: 0,
          error: skipped ? gettext('A file with this name already exists') : '',
          // Failed on the network rather than refused: worth sending again by itself.
          transient: false,
          retrying: false,
          outcome: '',
          savedName: '',
          uuid: null,
          duplicates: [],
        });
      }
      if (entries.length) this.expanded = true;
      this._pump();
    },

    statusText(item) {
      const size = window.formatFileSize;
      switch (item.status) {
        case 'queued': return this.paused ? gettext('Paused') : gettext('Waiting');
        case 'uploading':
          if (item.retrying) {
            return interpolate(
              gettext('Connection lost, retrying - %(loaded)s of %(total)s'),
              { loaded: size(item.loaded), total: size(item.size) },
              true
            );
          }
          // Every byte is sent: the server is still storing the file.
          if (item.size && item.loaded >= item.size) return gettext('Finishing up');
          return interpolate(gettext('%(loaded)s of %(total)s'), { loaded: size(item.loaded), total: size(item.size) }, true);
        case 'done':
          if (item.duplicates.length) {
            const [first, ...rest] = item.duplicates;
            if (!rest.length) return interpolate(gettext('Same content as %(path)s'), { path: first.path }, true);
            return interpolate(
              ngettext('Same content as %(path)s and %(count)s more', 'Same content as %(path)s and %(count)s more', rest.length),
              { path: first.path, count: rest.length },
              true
            );
          }
          if (item.outcome === 'replaced') return gettext('Replaced the existing file');
          if (item.outcome === 'renamed') return interpolate(gettext('Saved as %(name)s'), { name: item.savedName }, true);
          return size(item.size);
        case 'discarded': return gettext('Discarded');
        case 'cancelled': return gettext('Cancelled');
        default: return item.error;
      }
    },

    statusIcon(item) {
      if (item.status === 'done' && item.duplicates.length) return 'copy';
      return {
        queued: this.paused ? 'pause' : 'clock',
        done: 'circle-check',
        failed: 'circle-alert',
        skipped: 'circle-minus',
        cancelled: 'circle-x',
        discarded: 'trash-2',
      }[item.status] || 'file';
    },

    statusTone(item) {
      if (item.status === 'done') return item.duplicates.length ? 'text-warning' : 'text-success';
      return item.status === 'failed' ? 'text-error' : 'text-base-content/50';
    },

    cancel(id) {
      const item = this._find(id);
      if (!item || !PENDING.includes(item.status)) return;
      this._abort(id);
      item.status = 'cancelled';
      item.loaded = 0;
      this._pump();
    },

    cancelAll() {
      for (const item of this.items) {
        if (!PENDING.includes(item.status)) continue;
        this._abort(item.id);
        item.status = 'cancelled';
        item.loaded = 0;
      }
      this._pump();
    },

    retry(id) {
      const item = this._find(id);
      if (!item || !['failed', 'cancelled'].includes(item.status)) return;
      item.status = 'queued';
      item.error = '';
      this._pump();
    },

    retryFailed() {
      for (const item of this.items) {
        if (item.status !== 'failed') continue;
        item.status = 'queued';
        item.error = '';
      }
      this._pump();
    },

    // The files in flight finish: an aborted request cannot be resumed, and
    // one aborted after the server stored it would come back as a name
    // collision (or a second copy) on resume. Cancelling them is the way to
    // stop them now.
    pause() {
      this.paused = true;
    },

    resume() {
      this.paused = false;
      this._pump();
    },

    // The page is shown again, or the network is back: what was waiting on
    // the connection goes now instead of at the end of its wait, and what
    // gave up on it starts again.
    wake() {
      for (const request of inFlight.values()) {
        if (request.wake) request.wake();
      }
      for (const item of this.items) {
        if (item.status !== 'failed' || !item.transient) continue;
        item.status = 'queued';
        item.error = '';
        item.transient = false;
      }
      this._pump();
    },

    // Closing the panel empties it, cancelling what has not gone up yet.
    async close() {
      const pending = this.pendingCount;
      if (pending) {
        const confirmed = await confirm({
          title: gettext('Cancel uploads?'),
          message: interpolate(
            ngettext('%(count)s file has not finished uploading.', '%(count)s files have not finished uploading.', pending),
            { count: pending },
            true
          ),
          okLabel: gettext('Cancel uploads'),
          cancelLabel: gettext('Keep uploading'),
          okClass: 'btn-error',
          icon: 'cloud-upload',
          iconClass: 'bg-error/10 text-error',
        });
        if (!confirmed) return;
        this.cancelAll();
      }
      // A failed large file keeps what it sent for a retry; nobody will retry now.
      for (const item of this.items) {
        if (item.status === 'failed' && files.has(item.id)) release(files.get(item.id));
      }
      this.items = [];
      files.clear();
      this.paused = false;
    },

    get duplicateCount() {
      return this._duplicates().length;
    },

    async discard(id) {
      const item = this._find(id);
      if (item && (await this._discard([item]))) notify('uploads-changed');
    },

    async discardAllDuplicates() {
      // Two copies uploaded side by side each list the other; once one is
      // picked the other is the only copy left, and stays.
      const picked = new Set();
      const batch = [];
      for (const item of this._duplicates()) {
        if (item.duplicates.every((dup) => picked.has(dup.uuid))) continue;
        picked.add(item.uuid);
        batch.push(item);
      }
      if (await this._discard(batch)) notify('uploads-changed');
    },

    keep(id) {
      const item = this._find(id);
      if (item) item.duplicates = [];
    },

    keepAllDuplicates() {
      for (const item of this._duplicates()) item.duplicates = [];
    },

    _duplicates() {
      return this.items.filter((item) => item.status === 'done' && item.duplicates.length > 0);
    },

    // The whole batch goes to *discard* at once: it costs the server the
    // same few operations whether one file or a hundred are dropped.
    async _discard(items) {
      const candidates = items.filter((item) => item.status === 'done' && item.uuid);
      if (!candidates.length) return false;
      const discarded = new Set(await discard(
        candidates.map((item) => ({ uuid: item.uuid, name: item.savedName || item.name })),
      ));
      if (!discarded.size) return false;
      notify('uploaded-files-changed', { uuids: [...discarded] });
      for (const item of candidates) {
        if (!discarded.has(item.uuid)) continue;
        item.status = 'discarded';
        item.duplicates = [];
      }
      for (const other of this.items) {
        other.duplicates = other.duplicates.filter((dup) => !discarded.has(dup.uuid));
      }
      return true;
    },

    _find(id) {
      return this.items.find((item) => item.id === id);
    },

    _abort(id) {
      const request = inFlight.get(id);
      if (!request) return;
      inFlight.delete(id);
      request.abort();
    },

    _pump() {
      while (!this.paused && inFlight.size < MAX_IN_FLIGHT) {
        const item = this.items.find((candidate) => candidate.status === 'queued');
        if (!item) break;
        this._send(item);
      }
      if (changedSinceIdle && !this.pendingCount) {
        changedSinceIdle = false;
        notify('uploads-changed');
      }
    },

    // Asked once the file is up, without holding its slot: the upload is
    // done whatever this answers, and a row discarded meanwhile has nothing
    // left to offer.
    _findDuplicates(item) {
      duplicates(item.uuid).then(
        (copies) => {
          if (item.status === 'done' && Array.isArray(copies)) item.duplicates = copies;
        },
        () => {},
      );
    },

    _send(item) {
      item.status = 'uploading';
      item.loaded = 0;
      item.retrying = false;
      item.transient = false;
      const request = send(
        files.get(item.id),
        item,
        (loaded) => {
          if (inFlight.get(item.id) === request) item.loaded = loaded;
        },
        (retrying) => {
          if (inFlight.get(item.id) === request) item.retrying = retrying;
        },
      );
      inFlight.set(item.id, request);
      request.promise.then(
        ({ status, body }) => {
          if (inFlight.get(item.id) !== request) return;
          inFlight.delete(item.id);
          files.delete(item.id);
          item.retrying = false;
          changedSinceIdle = true;
          item.status = 'done';
          item.uuid = body.uuid || null;
          item.savedName = body.name || item.name;
          if (status === 200) item.outcome = 'replaced';
          else item.outcome = body.name && body.name !== item.name ? 'renamed' : 'created';
          // Only a row this request created can be discarded again; a
          // replaced file is the user's existing file with new content.
          if (item.outcome !== 'replaced' && item.uuid) this._findDuplicates(item);
          if (item.uuid) notify('uploaded-files-changed', { uuids: [item.uuid] });
          this._pump();
        },
        (error) => {
          if (inFlight.get(item.id) !== request) return;
          inFlight.delete(item.id);
          item.loaded = 0;
          item.retrying = false;
          if (error.nameCollision) {
            // The pre-check missed it (or the folder changed under us): the
            // server keeps the existing file, which is what "skip" means.
            files.delete(item.id);
            item.status = 'skipped';
            item.error = gettext('A file with this name already exists');
          } else {
            item.status = 'failed';
            item.error = error.message || gettext('Upload failed');
            item.transient = Boolean(error.transient);
          }
          this._pump();
        },
      );
    },
  };
};

window.sendFileUpload = function sendFileUpload(file, options, onProgress, onRetrying) {
  if (file.size >= RESUMABLE_THRESHOLD) {
    return window.sendResumableUpload(file, options, onProgress, onRetrying);
  }
  const { folderId, onConflict } = options;
  const xhr = new XMLHttpRequest();
  const promise = new Promise((resolve, reject) => {
    const form = new FormData();
    form.append('name', file.name);
    form.append('node_type', 'file');
    form.append('file', file);
    if (folderId) form.append('parent', folderId);
    if (onConflict) form.append('on_conflict', onConflict);

    // The request total counts the multipart envelope; scale to the file.
    const stopWatching = watchUploadProgress(xhr, () => reject(networkError()), (e) => {
      if (e.lengthComputable && e.total) onProgress(Math.floor((e.loaded / e.total) * file.size));
    });
    xhr.onload = () => {
      stopWatching();
      let body = {};
      try {
        body = JSON.parse(xhr.responseText);
      } catch (_) {}
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve({ status: xhr.status, body });
        return;
      }
      reject(uploadFailure(xhr.status, body));
    };
    xhr.onerror = () => {
      stopWatching();
      reject(networkError());
    };
    xhr.onabort = () => {
      stopWatching();
      reject(new Error(gettext('Cancelled')));
    };

    xhr.open('POST', '/api/v1/files');
    xhr.setRequestHeader('X-CSRFToken', getCSRFToken());
    xhr.send(form);
  });
  return { promise, abort: () => xhr.abort() };
};

// The upload session of each large file that went up partly, so a retry
// resumes it. Keyed by the File the user picked: the same file object comes
// back on a retry, and a WeakMap lets it go with the queue row.
const resumableSessions = new WeakMap();

const uploadSessionUrl = (uuid) => `/api/v1/files/uploads/${uuid}`;

// A failure the connection is to blame for, not the server's refusal.
function networkError() {
  return Object.assign(new Error(gettext('Network error')), { transient: true });
}

// Aborts *xhr* through *onStall()* - which settles the request first, so the
// abort reads as a lost connection rather than a cancel - once its body has
// gone UPLOAD_STALL_TIMEOUT without progress. It stands down once every byte
// is sent: the server then stores, hashes and may scan the file, a wait with
// no progress events that can rightly be long. Set up before send(); the
// returned function stops it when the request ends.
function watchUploadProgress(xhr, onStall, onProgress = () => {}) {
  let timer = null;
  let ended = false;
  const stop = () => {
    ended = true;
    clearTimeout(timer);
  };
  const arm = () => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      stop();
      onStall();
      xhr.abort();
    }, window.UPLOAD_STALL_TIMEOUT);
  };
  xhr.upload.onprogress = (e) => {
    onProgress(e);
    if (ended) return;
    if (e.lengthComputable && e.loaded >= e.total) stop();
    else arm();
  };
  xhr.upload.onload = stop;
  arm();
  return stop;
}

// A page the browser no longer shows, or that knows it is offline, cannot
// reach the server whatever it tries: failing then says nothing about the
// server, and the attempt is not counted.
function connectionUnavailable() {
  return window.document.visibilityState === 'hidden' || window.navigator?.onLine === false;
}

// Its message is empty when the refusal gave no reason: the queue words it.
function uploadFailure(status, body) {
  const error = new Error(window.apiErrorMessage(body, ''));
  error.nameCollision = status === 400 && Array.isArray(body.name);
  return error;
}

// Drops what the server holds of an upload nobody will resume.
window.releaseFileUpload = function releaseFileUpload(file) {
  const uuid = resumableSessions.get(file);
  if (!uuid) return;
  resumableSessions.delete(file);
  fetch(uploadSessionUrl(uuid), {
    method: 'DELETE',
    headers: { 'X-CSRFToken': getCSRFToken() },
  }).catch(() => {});
};

/**
 * Sends *file* in chunks through an upload session. Same contract as
 * sendFileUpload: `{ promise, abort }`, the promise answering what
 * `POST /api/v1/files` would.
 *
 * A step that fails on the network or on a server error is tried again after
 * a wait, *onRetrying(true)* saying so meanwhile; a chunk tried again after
 * landing in part is answered with where the server stands, and continues
 * from there. When the waits run out the upload fails, keeping its session
 * for a retry from the queue. A connection lost while the page is hidden or
 * offline does not count against the waits, and *wake()* ends the current
 * one early.
 */
window.sendResumableUpload = function sendResumableUpload(
  file, { folderId, onConflict }, onProgress, onRetrying = () => {},
) {
  let xhr = null;
  let cancelWait = null;
  let endWait = null;
  let aborted = false;

  const cancelled = () => Object.assign(new Error(gettext('Cancelled')), { cancelled: true });

  const request = (method, url, { body = null, headers = {}, onSent } = {}) => new Promise((resolve, reject) => {
    if (aborted) {
      reject(cancelled());
      return;
    }
    xhr = new XMLHttpRequest();
    xhr.open(method, url);
    xhr.setRequestHeader('X-CSRFToken', getCSRFToken());
    for (const [name, value] of Object.entries(headers)) xhr.setRequestHeader(name, value);
    // Without a body there is nothing to send: the whole wait is the server's.
    const stopWatching = body === null
      ? () => {}
      : watchUploadProgress(xhr, () => reject(networkError()), (e) => onSent && onSent(e.loaded));
    xhr.onload = () => {
      stopWatching();
      let data = {};
      try {
        data = JSON.parse(xhr.responseText);
      } catch (_) {}
      resolve({ status: xhr.status, body: data });
    };
    xhr.onerror = () => {
      stopWatching();
      reject(networkError());
    };
    xhr.onabort = () => {
      stopWatching();
      reject(cancelled());
    };
    xhr.send(body);
  });

  const wait = (ms) => new Promise((resolve, reject) => {
    const settle = (outcome) => {
      clearTimeout(timer);
      cancelWait = null;
      endWait = null;
      outcome();
    };
    const timer = setTimeout(() => settle(resolve), ms);
    cancelWait = () => settle(() => reject(cancelled()));
    endWait = () => settle(resolve);
  });

  // *send* again while the answer says to wait: a lost connection, a server
  // error, or *busy* - the server still writing what an earlier attempt sent.
  const persist = async (send, busy = () => false) => {
    let counted = 0;
    for (let attempt = 0; ; attempt++) {
      let response = null;
      let failure = null;
      try {
        response = await send();
      } catch (error) {
        if (error.cancelled) throw error;
        failure = error;
      }
      const transient = failure || response.status >= 500 || response.status === 408
        || response.status === 429 || busy(response);
      if (!transient) {
        onRetrying(false);
        return response;
      }
      if (!(failure && connectionUnavailable())) counted++;
      if (counted > RETRY_DELAYS.length) {
        if (failure) throw failure;
        return response;
      }
      onRetrying(true);
      await wait(RETRY_DELAYS[Math.min(attempt, RETRY_DELAYS.length - 1)]);
    }
  };

  const promise = (async () => {
    let uuid = resumableSessions.get(file);
    let offset = 0;
    let chunkSize = 0;
    if (uuid) {
      const { status, body } = await persist(() => request('GET', uploadSessionUrl(uuid)));
      if (status === 200) {
        offset = body.completed ? file.size : body.offset;
        chunkSize = body.chunk_size;
      } else {
        uuid = null;
        resumableSessions.delete(file);
      }
    }
    if (!uuid) {
      // Picked here so a retried open names the session the lost answer
      // was about, rather than reserving the bytes a second time.
      const requested = window.newUuid();
      const { status, body } = await persist(() => request('POST', '/api/v1/files/uploads', {
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          uuid: requested,
          name: file.name,
          size: file.size,
          parent: folderId || null,
          on_conflict: onConflict || 'error',
          mime_type: file.type || '',
        }),
      }));
      if (status !== 201 && status !== 200) throw uploadFailure(status, body);
      uuid = body.uuid;
      offset = body.offset;
      chunkSize = body.chunk_size;
      resumableSessions.set(file, uuid);
      // Cancelled while the session was being opened: abort() found none to drop.
      if (aborted) {
        window.releaseFileUpload(file);
        throw cancelled();
      }
    }

    const fail = (status, body) => {
      // Refused for good: nothing to resume.
      window.releaseFileUpload(file);
      return uploadFailure(status, body);
    };

    for (;;) {
      while (offset < file.size) {
        const start = offset;
        const end = Math.min(start + chunkSize, file.size);
        const { status, body } = await persist(
          () => request('PATCH', uploadSessionUrl(uuid), {
            headers: {
              'Content-Type': 'application/octet-stream',
              'Content-Range': `bytes ${start}-${end - 1}/${file.size}`,
            },
            body: file.slice(start, end),
            onSent: (loaded) => onProgress(start + loaded),
          }),
          (response) => response.status === 409 && response.body.offset === start,
        );
        // 409: an earlier attempt landed after all; 400: this one was cut.
        // A 409 at the same offset is a server still busy after every wait.
        const moved = typeof body.offset === 'number' && !(status === 409 && body.offset === start);
        if (moved && [200, 400, 409].includes(status)) {
          offset = body.offset;
          onProgress(offset);
          continue;
        }
        if (status >= 500 || status === 409) throw networkError();
        throw fail(status, body);
      }

      const { status, body } = await persist(
        () => request('POST', `${uploadSessionUrl(uuid)}/finalize`),
        (response) => response.status === 409 && response.body.offset === file.size,
      );
      if (status === 200 || status === 201) {
        resumableSessions.delete(file);
        return { status, body };
      }
      if (status === 409 && typeof body.offset === 'number' && body.offset < file.size) {
        offset = body.offset;
        continue;
      }
      if (status >= 500 || status === 409) throw networkError();
      throw fail(status, body);
    }
  })();

  return {
    promise,
    abort: () => {
      aborted = true;
      if (cancelWait) cancelWait();
      if (xhr) xhr.abort();
      window.releaseFileUpload(file);
    },
    wake: () => {
      if (endWait) endWait();
    },
  };
};

// The live files already holding the content of an uploaded one: each a File
// (`uuid`, `name`, `path`).
window.fetchUploadDuplicates = async function fetchUploadDuplicates(uuid) {
  const response = await fetch(
    `/api/v1/files/${uuid}/duplicates?limit=${window.fileActions.REQUEST_LIMIT}`,
    { headers: { Accept: 'application/json' }, credentials: 'same-origin' },
  );
  return response.ok ? response.json() : [];
};

// One trash then one purge for the whole batch, so the discarded copies do
// not linger in the trash. Resolves with the uuids that left their folder.
window.discardFileUploads = async function discardFileUploads(uploads) {
  // A cancelled or interrupted operation still acted on the items it got to,
  // in the order they were sent. A report that counts more failures than it
  // lists cannot tell which items they were, so none of it counts as done.
  const doneUuids = async (kind, uuids) => {
    let report;
    try {
      report = await window.fileOperations.run(kind, uuids);
    } catch (_) {
      return [];
    }
    const errors = report.errors || [];
    if (((report.counts && report.counts.failed) || 0) > errors.length) return [];
    const failed = new Set(errors.map((error) => error.uuid));
    return uuids.slice(0, report.processed || 0).filter((uuid) => !failed.has(uuid));
  };
  const report = (left, alert, single, several) => {
    if (!left.length) return;
    const text = left.length === 1
      ? interpolate(single, { name: left[0].name }, true)
      : interpolate(several(left.length), { count: left.length }, true);
    alert(text);
  };

  const trashed = new Set(await doneUuids('trash', uploads.map((upload) => upload.uuid)));
  report(
    uploads.filter((upload) => !trashed.has(upload.uuid)),
    (text) => window.AppAlert.error(text),
    gettext('Failed to discard %(name)s'),
    (n) => ngettext('Failed to discard %(count)s file', 'Failed to discard %(count)s files', n),
  );
  if (!trashed.size) return [];

  const purged = new Set(await doneUuids('purge', [...trashed]));
  report(
    uploads.filter((upload) => trashed.has(upload.uuid) && !purged.has(upload.uuid)),
    (text) => window.AppAlert.warning(text),
    gettext('%(name)s was moved to trash but could not be permanently discarded'),
    (n) => ngettext(
      '%(count)s file was moved to trash but could not be permanently discarded',
      '%(count)s files were moved to trash but could not be permanently discarded',
      n,
    ),
  );
  return [...trashed];
};

/**
 * Keeps the screen on while *hold(true)* says so. The browser lets go of the
 * lock whenever the page is hidden, so *refresh()* takes it again once the
 * page is shown. A browser without the API, or one that refuses (battery
 * saver, a frame not allowed to), leaves the screen to its own timeout.
 */
window.createScreenWakeLock = function createScreenWakeLock(wakeLock, isVisible) {
  let wanted = false;
  let lock = null;
  let requesting = false;

  const acquire = () => {
    if (!wakeLock || !wanted || lock || requesting || !isVisible()) return;
    requesting = true;
    wakeLock.request('screen').then(
      (granted) => {
        requesting = false;
        if (!wanted) {
          granted.release().catch(() => {});
          return;
        }
        lock = granted;
        granted.addEventListener('release', () => {
          if (lock === granted) lock = null;
        });
      },
      () => {
        requesting = false;
      },
    );
  };

  return {
    hold(active) {
      wanted = active;
      if (active) {
        acquire();
        return;
      }
      if (!lock) return;
      const held = lock;
      lock = null;
      held.release().catch(() => {});
    },
    refresh: acquire,
  };
};

document.addEventListener('alpine:init', () => {
  Alpine.store('uploads', window.createUploadQueue({
    send: window.sendFileUpload,
    discard: window.discardFileUploads,
    notify: (type, detail) => window.dispatchEvent(new CustomEvent(type, { detail })),
    // AppDialog is a top-level const of dialogs.js: a global binding, not a property of window.
    confirm: (options) => AppDialog.confirm(options),
    release: window.releaseFileUpload,
    duplicates: window.fetchUploadDuplicates,
  }));

  const screenLock = window.createScreenWakeLock(
    window.navigator?.wakeLock,
    () => document.visibilityState === 'visible',
  );
  Alpine.effect(() => screenLock.hold(Alpine.store('uploads').transferring));

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible') return;
    screenLock.refresh();
    Alpine.store('uploads').wake();
  });
  window.addEventListener('online', () => Alpine.store('uploads').wake());

  // Leaving the page aborts every request still in flight.
  window.addEventListener('beforeunload', (e) => {
    if (!Alpine.store('uploads').pendingCount) return;
    e.preventDefault();
    e.returnValue = '';
  });
});
