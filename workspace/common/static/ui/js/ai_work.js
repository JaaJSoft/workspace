// An assistant at work on a reply, for ui/partials/ai_work_bubble.html: the
// round it is on, and the tools it runs. A component spreads aiWorkMixin(),
// and hands it what the stream says of the one reply it shows. The page loads
// ui/js/ai_tool_call.js too.

// The rows kept of a reply that runs more tools than one reads.
const MAX_BOT_STEPS = 30;

// Whether *round* is newer than *known*: a later reply first (replies of one
// conversation can follow each other with no end announced between them),
// then a later round of the same reply. A reply's start is an ISO string in
// an event and milliseconds once shown.
window.isLaterBotRound = function isLaterBotRound(known, round) {
  if (!known) return true;
  const startOf = (r) => (typeof r.started === 'number' ? r.started : Date.parse(r.started));
  const knownStart = startOf(known);
  const start = startOf(round);
  if (start !== knownStart) return start > knownStart;
  return round.round >= known.round;
};

window.aiWorkMixin = function aiWorkMixin() {
  return {
    // The tools run for the reply, in call order: the attributes of their
    // <ai-tool-call>, with `id`, `running` and `failed`.
    botSteps: [],
    // The round the reply is on: { round, started (ms), text, thinking },
    // null before its first round of tools. botNow ticks every second
    // while it is set, so the elapsed time it shows keeps counting.
    botStatus: null,
    botNow: 0,
    _botClock: null,

    // A round dispatches independent tools together, so "is anything
    // still running" is not "is there a last step" - it has to be asked of
    // every row. Drives the thinking dots, which stand for the part of the
    // work no tool announces: the model composing the reply.
    botStepsRunning() {
      return this.botSteps.some(step => step.running);
    },

    clearBotWork() {
      this.botSteps = [];
      this.botStatus = null;
      if (this._botClock) {
        clearInterval(this._botClock);
        this._botClock = null;
      }
    },

    // A call is told twice: its start, naming the tool and what it was called
    // with, and its end, carrying its id and its outcome. A round runs independent
    // tools together, so the one that ends is not necessarily the last shown.
    startBotStep({ uuid, tool, arguments: calledWith }) {
      // A step can arrive twice: a tab joining a stream already open is
      // handed the queued steps, and gets the stream's copy of one queued
      // at that moment.
      if (this.hasBotStep({ uuid })) return;
      this.botSteps.push({
        id: uuid,
        running: true,
        failed: false,
        ...window.aiToolCall.attributesFor(tool, calledWith),
      });
      if (this.botSteps.length > MAX_BOT_STEPS) this.botSteps.shift();
    },

    // The start of a call may never have come, and there is then no row.
    hasBotStep({ uuid }) {
      return this.botSteps.some((step) => step.id === uuid);
    },

    // "done", "failed", or "asked": the tool asked the user to confirm and did
    // nothing, which its label, in the past tense, would say it did.
    finishBotStep({ uuid, outcome }) {
      const step = this.botSteps.find((each) => each.id === uuid);
      if (!step) return;
      step.running = false;
      step.failed = outcome === 'failed';
      if (outcome === 'asked') step.label = step.askedLabel;
    },

    // Rounds arrive in order, except the one a stream replays when it opens,
    // which may be older than the one shown.
    showBotRound(round) {
      if (window.isLaterBotRound(this.botStatus, round)) this.setBotStatus(round);
    },

    setBotStatus({ round, started, text, thinking }) {
      this.botStatus = { round, started: Date.parse(started), text, thinking };
      this.botNow = Date.now();
      if (!this._botClock) this._botClock = setInterval(() => { this.botNow = Date.now(); }, 1000);
    },

    // "Round 3 · 4:07": how far the reply has come, and for how long.
    botStatusHeading() {
      if (!this.botStatus) return '';
      const seconds = Math.max(0, Math.floor((this.botNow - this.botStatus.started) / 1000));
      const pad = (n) => String(n).padStart(2, '0');
      const hours = Math.floor(seconds / 3600);
      const minutes = Math.floor(seconds / 60) % 60;
      const elapsed = hours
        ? `${hours}:${pad(minutes)}:${pad(seconds % 60)}`
        : `${minutes}:${pad(seconds % 60)}`;
      return interpolate(
        gettext('Round %(round)s · %(elapsed)s'),
        { round: this.botStatus.round, elapsed },
        true,
      );
    },

    // What the round is for: what the model said with it, or else the end
    // of its reasoning, which is where it names its next move.
    botStatusText() {
      return this.botStatus?.text || this.botStatus?.thinking || '';
    },
  };
};
