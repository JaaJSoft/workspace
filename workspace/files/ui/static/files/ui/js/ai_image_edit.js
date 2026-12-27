// The image viewer's AI edit: a prompt draws a new version of the image, each
// version can be compared with the original, refined, drawn again or saved
// next to it. The file itself never changes.
//
// Spread into imageViewerData() (image_viewer.html), which lays the pictures
// out. A version is
//   { id, url, width, height, prompt, sent, from, saved }
// where `prompt` is what the user typed, `sent` what the image model was told
// (the same, unless the vision model reworded it) and `from` the id of the
// version it was drawn from, null for the original.
window.aiImageEditMixin = function aiImageEditMixin({ fileUuid, fileParent, fileName, refine }) {
  // The bytes behind each version's URL: the next edit refines them and the
  // saved copy is made of them.
  const blobs = new Map();
  let nextId = 1;
  // The request on its way; null once it is answered or given up on.
  let request = null;

  function endpoint(name) {
    return '/api/v1/files/' + fileUuid + '/' + name;
  }

  // The response, or null for a request that never reached the server: the
  // browser words that failure in English. A cancelled request still throws.
  async function post(url, body, signal) {
    try {
      return await fetch(url, {
        method: 'POST',
        headers: { 'X-CSRFToken': getCSRFToken() },
        credentials: 'same-origin',
        body,
        signal,
      });
    } catch (err) {
      if (signal && signal.aborted) throw err;
      return null;
    }
  }

  async function refusal(resp, fallback) {
    return new Error(await window.apiErrorFrom(resp, fallback));
  }

  // How often a task is read again while a worker draws.
  const POLL_MS = 1000;
  // Past this, no worker is going to answer.
  const WAIT_MS = 10 * 60 * 1000;
  // Reads in a row that may get no response: one more gives the edit up.
  const POLL_MISSES = 5;

  function pause(signal) {
    return new Promise((resolve) => {
      const done = () => {
        clearTimeout(timer);
        signal.removeEventListener('abort', done);
        resolve();
      };
      const timer = setTimeout(done, POLL_MS);
      signal.addEventListener('abort', done);
    });
  }

  // A GET that answers like `post`: null when the server was not reached.
  async function read(url, signal) {
    try {
      return await fetch(url, { credentials: 'same-origin', signal });
    } catch (err) {
      if (signal.aborted) throw err;
      return null;
    }
  }

  // Starts an edit and waits for its task to end: what `collect` makes of the
  // completed task, under the same deadline, or an Error worded for the user.
  async function completed(name, body, signal, fallback, collect) {
    // Cuts a request or an answer that stalls, as well as the wait between two.
    const expiry = AbortSignal.timeout(WAIT_MS);
    const wait = AbortSignal.any([signal, expiry]);
    try {
      let resp = await post(endpoint(name), body, wait);
      let task = null;
      let misses = 0;
      for (;;) {
        if (resp && resp.ok) {
          task = await resp.json();
          misses = 0;
          if (task.status === 'completed') return await collect(task, wait);
          if (task.status === 'failed') throw new Error(task.error || fallback);
        } else {
          misses += 1;
          // Only a read that got no response is worth asking again.
          if (resp || !task || misses > POLL_MISSES) throw await refusal(resp, fallback);
        }
        await pause(wait);
        wait.throwIfAborted();
        resp = await read('/api/v1/ai/tasks/' + task.uuid, wait);
      }
    } catch (err) {
      if (expiry.aborted && !signal.aborted) {
        throw new Error(gettext('The image model took too long to answer.'));
      }
      throw err;
    }
  }

  function measure(url) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve({ width: img.naturalWidth, height: img.naturalHeight });
      img.onerror = () => reject(new Error(gettext('The image model answered no picture.')));
      img.src = url;
    });
  }

  return {
    aiOpen: false,
    aiPrompt: '',
    // An output size of the API, '' for the image's own proportions.
    aiSize: '',
    // Whether a vision model rewords the prompt first.
    aiRefine: refine,
    // What is being waited for: null, 'reading' or 'drawing'.
    aiStage: null,
    aiError: null,
    aiNotice: null,
    aiVersions: [],
    // The version on screen, null for the original.
    aiShownId: null,
    aiComparing: true,
    // How much of the original the comparison uncovers, from the left, in %.
    aiSplit: 50,
    aiSaving: false,
    // A version was drawn since the last one saved. Saving one is choosing
    // it among those on screen: they are not worth a question any more.
    _aiUnsaved: false,

    aiShown() {
      return this.aiVersions.find((version) => version.id === this.aiShownId) || null;
    },

    aiShow(id) {
      this.aiShownId = id;
    },

    // The version drawn over the original, uncovered from the split on.
    aiVersionStyle() {
      return { clipPath: this.aiComparing ? `inset(0 0 0 ${this.aiSplit}%)` : 'none' };
    },

    openAiEdit() {
      this.aiOpen = true;
      this.zoomLevel = 1;
      this.rotation = 0;
      // On a touch screen the keyboard would cover the image right away.
      if (window.matchMedia('(pointer: fine)').matches) {
        this.$nextTick(() => this.$refs.aiPrompt && this.$refs.aiPrompt.focus());
      }
    },

    async closeAiEdit() {
      if (this._aiHasUnsaved() && !await this._aiConfirmLeave()) return;
      this._aiForget();
      this.aiOpen = false;
      this.zoomLevel = 1;
    },

    _aiHasUnsaved() {
      return !!this.aiStage || this._aiUnsaved;
    },

    _aiConfirmLeave() {
      return AppDialog.confirm({
        title: gettext('Discard the AI edits?'),
        message: gettext('The versions you have not saved will be lost.'),
        okLabel: gettext('Discard'),
        cancelLabel: gettext('Keep editing'),
        okClass: 'btn-error',
        icon: 'triangle-alert',
        iconClass: 'bg-warning/15 text-warning',
      });
    },

    // Answers the viewer shell's viewer-leaving.
    aiHoldLeave(holds) {
      if (this._aiHasUnsaved()) holds.push(() => this._aiConfirmLeave());
    },

    _aiForget() {
      this.aiCancel();
      for (const version of this.aiVersions) URL.revokeObjectURL(version.url);
      blobs.clear();
      this.aiVersions = [];
      this._aiUnsaved = false;
      this.aiShownId = null;
      this.aiPrompt = '';
      this.aiError = null;
      this.aiNotice = null;
    },

    aiCancel() {
      if (request) request.abort();
      request = null;
      this.aiStage = null;
    },

    async aiToggleRefine() {
      const chosen = !this.aiRefine;
      this.aiRefine = chosen;
      try {
        await window.saveUserSetting('files', 'ai_edit_refine', chosen);
      } catch (err) {
        // It still holds for this image, which is what was asked for.
        console.warn('Could not keep the AI edit preference', err);
      }
    },

    // Edits what is on screen: the original, or the version shown.
    aiGenerate() {
      const prompt = this.aiPrompt.trim();
      if (!prompt) return Promise.resolve();
      return this._aiDraw({ prompt, from: this.aiShownId, sent: null });
    },

    // The same request once more: image models never draw twice the same.
    aiRetry() {
      const version = this.aiShown();
      if (!version) return Promise.resolve();
      return this._aiDraw({ prompt: version.prompt, from: version.from, sent: version.sent });
    },

    _aiBody(prompt, from) {
      const body = new FormData();
      body.append('prompt', prompt);
      if (from !== null) body.append('file', blobs.get(from), 'edit.png');
      return body;
    },

    async _aiDraw({ prompt, from, sent }) {
      if (this.aiStage) return;
      const own = new AbortController();
      request = own;
      this.aiError = null;
      this.aiNotice = null;
      try {
        let told = sent;
        if (!told && this.aiRefine) {
          this.aiStage = 'reading';
          told = await this._aiReword(prompt, from, own.signal);
          if (own.signal.aborted) return;
          if (!told) this.aiNotice = gettext('Your prompt could not be improved, so it was used as written.');
        }
        told = told || prompt;
        this.aiStage = 'drawing';
        const body = this._aiBody(told, from);
        if (this.aiSize) body.append('size', this.aiSize);
        const failed = gettext('The image could not be edited.');
        const drawn = await completed('ai-edit', body, own.signal, failed, async (task, wait) => {
          if (!task.content_url) throw new Error(failed);
          const picture = await read(task.content_url, wait);
          if (!picture || !picture.ok) throw await refusal(picture, failed);
          return picture.blob();
        });
        await this._aiAdd(drawn, { prompt, sent: told, from }, own.signal);
      } catch (err) {
        if (!own.signal.aborted) this.aiError = err.message;
      } finally {
        // A cancelled request must not end the one started after it.
        if (request === own) {
          request = null;
          this.aiStage = null;
        }
      }
    },

    // The prompt in the vision model's words, null when it has none: the
    // edit then goes on with the user's.
    async _aiReword(prompt, from, signal) {
      try {
        const body = this._aiBody(prompt, from);
        return await completed('ai-edit-prompt', body, signal, '', (task) => task.result);
      } catch (err) {
        if (signal.aborted) throw err;
        return null;
      }
    },

    async _aiAdd(blob, drawn, signal) {
      const url = URL.createObjectURL(blob);
      let size;
      try {
        size = await measure(url);
      } catch (err) {
        URL.revokeObjectURL(url);
        throw err;
      }
      if (signal.aborted) {
        URL.revokeObjectURL(url);
        return;
      }
      const id = nextId;
      nextId += 1;
      blobs.set(id, blob);
      this.aiVersions.push({ id, url, ...size, ...drawn, saved: false });
      this._aiUnsaved = true;
      this.aiShownId = id;
      this.aiSplit = 50;
      // What was typed while waiting is the next request.
      if (this.aiPrompt.trim() === drawn.prompt) this.aiPrompt = '';
    },

    // A copy in the original's folder, under a name of its own.
    async aiSave() {
      const version = this.aiShown();
      if (!version || version.saved || this.aiSaving) return;
      this.aiSaving = true;
      this.aiError = null;
      const name = window.aiEditedName(fileName);
      const body = new FormData();
      body.append('name', name);
      body.append('node_type', 'file');
      body.append('on_conflict', 'rename');
      body.append('file', blobs.get(version.id), name);
      if (fileParent) body.append('parent', fileParent);
      try {
        const resp = await post('/api/v1/files', body);
        if (!resp || !resp.ok) {
          throw await refusal(resp, gettext('The copy could not be saved.'));
        }
        const saved = await resp.json();
        version.saved = true;
        this._aiUnsaved = false;
        window.dispatchEvent(new CustomEvent('files-changed'));
        window.AppAlert.success(
          interpolate(gettext('Saved as %(name)s'), { name: saved.name }, true),
          { actions: [{ label: gettext('Open'), onClick: () => this._aiOpenCopy(saved) }] },
        );
      } catch (err) {
        this.aiError = err.message;
      } finally {
        this.aiSaving = false;
      }
    },

    _aiOpenCopy(saved) {
      window.dispatchEvent(new CustomEvent('open-file-viewer', {
        detail: { uuid: saved.uuid, name: saved.name, type: saved.type },
      }));
    },
  };
};

// The name the edited copy of `name` is saved under: image models draw PNGs.
window.aiEditedName = function aiEditedName(name) {
  const dot = name.lastIndexOf('.');
  return (dot > 0 ? name.slice(0, dot) : name) + '_edited.png';
};
