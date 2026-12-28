// The page of a call: who is in it, what each of them sends, and its chat.
//
// It is in the call for as long as it is open. Coming in again, from another
// page or after a reload, makes another participant of the same person.

(function () {
  const HEARTBEAT_MS = 5000;
  const CLOCK_MS = 1000;
  const METER_MS = 100;
  // How loud a voice is, as audioLevelOf() tells it.
  const SPEAKING = 0.05;
  const CAMERA = { video: { width: { ideal: 1280 }, height: { ideal: 720 } } };
  // Held by `pinned` once someone asked for everyone alike.
  const NOBODY = 'nobody';
  const NOT_JOINED = gettext('Could not join the call.');

  // What the page holds of the call it is in.
  function emptyCall() {
    return {
      // The participant this page is.
      me: null,
      participants: [],
      liveSince: null,
      // What this page sends.
      media: { audio: true, video: false, screen: false },
      // By participant: the MediaStream their tile plays, and whether they
      // are speaking.
      streams: {},
      speaking: {},
      // Who is shown large: a participant, NOBODY, or null for whoever shares
      // their screen.
      pinned: null,
      chatOpen: false,
      messages: [],
      unread: 0,
      draft: '',
    };
  }

  window.callPage = function callPage(callUuid, sounds) {
    // Kept off `this`, which Alpine wraps in proxies: a connection or an
    // audio node is only itself unwrapped.
    const audio = new AudioContext();
    const levels = new Map();
    const captures = latestOnly();
    let timers = [];
    let microphone = null;
    let video = null;
    let mesh = null;
    // Settled once the page is in the call and knows who else is, or is out.
    // What it is told meanwhile waits for it, in order.
    let entered = null;

    function cue(name) {
      if (sounds) playCallCue(audio, name);
    }

    return {
      // 'joining', 'in', or 'out' and then `why`.
      stage: 'joining',
      why: '',
      now: Date.now(),
      canShareScreen: Boolean(navigator.mediaDevices?.getDisplayMedia),
      ...emptyCall(),

      init() {
        this.join();
      },

      // ── Coming and going ────────────────────────────────

      join() {
        this.stage = 'joining';
        entered = this._enter().catch(() => this.leave(NOT_JOINED));
        return entered;
      },

      async _enter() {
        try {
          microphone = await navigator.mediaDevices.getUserMedia({ audio: true });
        } catch {
          this.leave(gettext('Microphone permission is required to join a call.'));
          return;
        }
        // The browser holds it back in a page nobody clicked in yet, until that
        // page has a microphone.
        audio.resume();
        const entry = await callsApi.send(`/${callUuid}/participants`);
        if (!entry?.ok) {
          this.leave(await apiErrorFrom(entry, NOT_JOINED));
          return;
        }
        this.me = (await entry.json()).uuid;
        const [call, iceServers] = await Promise.all([
          callsApi.read(`/${callUuid}`),
          callsApi.read('/ice-servers'),
        ]);
        // Empty when the server no longer counts this page in it.
        if (!call?.live_since || !iceServers) {
          this.leave(NOT_JOINED);
          return;
        }

        mesh = new CallMesh({
          iceServers,
          microphone,
          send: (recipient, signal) => this._post('signal', { recipient, signal }),
          onStream: (uuid, stream) => {
            this.streams[uuid] = stream;
            this._listenTo(uuid, stream);
          },
        });
        this._listenTo(this.me, microphone);
        for (const participant of call.participants) this._welcome(participant);
        this.liveSince = Date.parse(call.live_since);
        timers = [
          setInterval(() => this._beat(), HEARTBEAT_MS),
          setInterval(() => { this.now = Date.now(); }, CLOCK_MS),
          setInterval(() => {
            for (const [uuid, level] of levels) this.speaking[uuid] = level() > SPEAKING;
          }, METER_MS),
        ];
        this.stage = 'in';
        cue('join');
      },

      // Settled once the server has answered.
      async leave(why = gettext('You left the call.')) {
        const answer = this.me
          && callsApi.send(`/participants/${this.me}`, { method: 'DELETE', keepalive: true });
        this._out(why);
        await answer;
      },

      // A tab that closes itself right after making a request can take it along,
      // `keepalive` or not: this one waits for the answer.
      async leaveAndClose() {
        await this.leave();
        // Unless the person came in again meanwhile.
        if (this.stage === 'out') window.close();
      },

      _out(why) {
        if (this.stage === 'out') return;
        if (this.me) cue('leave');
        timers.forEach(clearInterval);
        captures.cancel();
        mesh?.close();
        for (const track of [...(microphone?.getTracks() ?? []), video]) track?.stop();
        levels.clear();
        Object.assign(this, emptyCall(), { stage: 'out', why });
      },

      _post(action, body) {
        return callsApi.send(`/participants/${this.me}/${action}`, { body });
      },

      // Says that the page is still there, and what it sends.
      async _beat() {
        const { me } = this;
        const answer = await this._post('heartbeat', { media_state: this.media });
        if (answer?.status === 404 && me === this.me) this._dropped();
      },

      _dropped() {
        this._out(gettext('You are no longer in the call: it was opened on another page, or the connection was lost.'));
      },

      // ── What the server tells ───────────────────────────

      async onJoined(participant) {
        await entered;
        if (!this.me || participant.call !== callUuid || this._find(participant.uuid)) return;
        this._welcome(participant);
        cue('peerJoin');
      },

      async onUpdated({ uuid, media_state: mediaState }) {
        await entered;
        const participant = this._find(uuid);
        // This page knows first what it sends itself.
        if (participant && uuid !== this.me) participant.media_state = mediaState;
      },

      async onLeft({ uuid }) {
        await entered;
        if (!this._find(uuid)) return;
        if (uuid === this.me) {
          this._dropped();
          return;
        }
        mesh.disconnect(uuid);
        levels.delete(uuid);
        delete this.streams[uuid];
        delete this.speaking[uuid];
        this.participants = this.participants.filter((one) => one.uuid !== uuid);
        cue('peerLeave');
      },

      async onSignal({ participant, recipient, signal }) {
        await entered;
        if (this.me && recipient === this.me) mesh.receive(participant, signal);
      },

      async onSaid({ call, sender, text }) {
        await entered;
        if (!this.me || call !== callUuid) return;
        this.messages.push({ sender, text, at: new Date().toISOString() });
        if (!this.chatOpen) this.unread += 1;
      },

      // ── Who is there ────────────────────────────────────

      _find(uuid) {
        return this.participants.find((one) => one.uuid === uuid);
      },

      _welcome(participant) {
        if (participant.uuid === this.me) {
          this.participants.push({ ...participant, media_state: this.media });
          return;
        }
        this.participants.push(participant);
        // The other page compares the same two uuids: one of them leads.
        mesh.connect(participant.uuid, this.me > participant.uuid);
      },

      _listenTo(uuid, stream) {
        if (!levels.has(uuid) && stream.getAudioTracks().length) {
          levels.set(uuid, audioLevelOf(audio, stream));
        }
      },

      others() {
        return this.participants.filter(({ uuid }) => uuid !== this.me);
      },

      participantCount() {
        const count = this.participants.length;
        return interpolate(ngettext('%(count)s participant', '%(count)s participants', count), { count }, true);
      },

      // mm:ss, and hh:mm:ss once an hour has passed.
      duration() {
        const seconds = Math.max(0, Math.floor((this.now - this.liveSince) / 1000));
        const parts = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60];
        if (!parts[0]) parts.shift();
        return parts.map((part) => String(part).padStart(2, '0')).join(':');
      },

      // ── What this page sends ────────────────────────────

      toggleMicrophone() {
        this.media.audio = !this.media.audio;
        for (const track of microphone.getTracks()) track.enabled = this.media.audio;
        this._beat();
        cue(this.media.audio ? 'unmute' : 'mute');
      },

      // `kind` is 'video' for the camera, or 'screen'. One takes the place of
      // the other.
      async toggleVideo(kind) {
        if (this.media[kind]) {
          this._showVideo(null, null);
          return;
        }
        const request = captures.start();
        let stream;
        try {
          stream = kind === 'screen'
            ? await navigator.mediaDevices.getDisplayMedia({ video: true })
            : await navigator.mediaDevices.getUserMedia(CAMERA);
        } catch {
          // Closing the browser's list of screens refuses nothing.
          if (kind === 'video') AppAlert.error(gettext('Camera permission is required to turn on video.'));
          return;
        }
        const [track] = stream.getVideoTracks();
        if (!request.isCurrent()) {
          track.stop();
          return;
        }
        // Stopped from the browser's own bar, or unplugged.
        track.onended = () => this._showVideo(null, null);
        this._showVideo(track, kind);
      },

      _showVideo(track, kind) {
        video?.stop();
        video = track;
        mesh.showVideo(track);
        this.streams[this.me] = track && new MediaStream([track]);
        this.media.video = kind === 'video';
        this.media.screen = kind === 'screen';
        this._beat();
      },

      // ── The tiles ───────────────────────────────────────

      // Plays in `element` what comes in from a participant. Set again, the
      // same stream would start over.
      play(element, uuid) {
        const stream = this.streams[uuid] ?? null;
        if (element.srcObject !== stream) element.srcObject = stream;
      },

      showsVideo({ media_state: { video: camera, screen } }) {
        return camera || screen;
      },

      spotlight() {
        if (this.pinned === NOBODY) return null;
        const shown = this._find(this.pinned) ?? this.others().find((one) => one.media_state.screen);
        return shown?.uuid ?? null;
      },

      // Where someone stands on the page: 'large', in the 'strip' under whoever
      // is, in the 'corner' for oneself, or in the 'grid'.
      place({ uuid }) {
        const large = this.spotlight();
        if (large) return uuid === large ? 'large' : 'strip';
        return uuid === this.me ? 'corner' : 'grid';
      },

      // Shows a participant large, or everyone alike when they already are.
      pin(uuid) {
        this.pinned = uuid === this.spotlight() ? NOBODY : uuid;
      },

      // How many tiles go side by side, on a wide screen and on a tall one: a
      // grid as square as it can be, or a single row under whoever is shown
      // large.
      columns() {
        const count = Math.max(1, this.participants.length - 1);
        if (this.spotlight()) return { '--wide': count, '--tall': count };
        const wide = Math.ceil(Math.sqrt(count));
        return { '--wide': wide, '--tall': Math.ceil(count / wide) };
      },

      // ── The chat ────────────────────────────────────────

      toggleChat() {
        this.chatOpen = !this.chatOpen;
        if (!this.chatOpen) return;
        this.unread = 0;
        this.$nextTick(() => this.$refs.draft.focus());
      },

      async say() {
        const text = this.draft.trim();
        if (!text) return;
        this.draft = '';
        const answer = await this._post('say', { text });
        if (answer?.ok) return;
        this.draft = this.draft || text;
        AppAlert.error(await apiErrorFrom(answer, gettext('Could not send the message.')));
      },
    };
  };
})();
