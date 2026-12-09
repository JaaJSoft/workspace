// Photos: face grouping - the People tab, a person's page, the naming,
// "People in this photo" and merge dialogs. Spread into photosApp()
// (photos.js), so it holds methods only: a getter would be frozen by the
// spread.
//
// A "card" is what the People grid shows: a named person gathering every
// cluster of theirs ({ uuid: null, clusters: [...], person: {...} }) or an
// unnamed cluster ({ uuid, clusters: [uuid], person: null }).

const FACES_API = '/api/v1/photos';
const PEOPLE_API = '/api/v1/people';
// The most rows a list of the API gives at once.
const FACES_PAGE_SIZE = 1000;
const CLUSTER_MENU_WIDTH = 224;
const CLUSTER_MENU_HEIGHT = 260;
const FACES_POLL_MS = 10000;

function facesJson(id) {
  const el = document.getElementById(id);
  if (!el) return null;
  try {
    return JSON.parse(el.textContent);
  } catch (_) {
    return null;
  }
}

// Whether a batch was refused for naming a row gone since the page was drawn
// (a photo analyzed again, trashed or hidden): the whole request is refused,
// the rows named under `uuids`, and only reading the page again drops them.
function facesStale(err) {
  return err.status === 400 && !!err.data && Array.isArray(err.data.uuids);
}

// Rejects with an Error whose `data` is the parsed error body, when there is
// one: a refused merge names the people to choose between there.
async function facesFetch(url, { method = 'GET', body } = {}) {
  const response = await fetch(url, {
    method,
    headers: {
      'Content-Type': 'application/json',
      'X-CSRFToken': getCSRFToken(),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    const error = new Error(window.apiErrorMessage(
      data, interpolate(gettext('Request failed (%(status)s)'), { status: response.status }, true),
    ));
    error.data = data;
    error.status = response.status;
    throw error;
  }
  return response;
}

async function facesRequest(url, options) {
  const response = await facesFetch(url, options);
  return response.status === 204 ? null : response.json();
}

// Every row of a paged list, whatever its length. `url` carries its filters.
async function facesList(url) {
  const rows = [];
  for (let offset = 0; ; offset += FACES_PAGE_SIZE) {
    const response = await facesFetch(`${url}&limit=${FACES_PAGE_SIZE}&offset=${offset}`);
    rows.push(...await response.json());
    if (response.headers.get('X-Has-More') !== 'true') return rows;
  }
}

// The clusters the People grid shows, largest first; `unnamed` keeps those
// named after nobody.
function visibleClusters({ unnamed = false } = {}) {
  return facesList(`${FACES_API}/clusters?hidden=false${unnamed ? '&person=none' : ''}`);
}

function photoFaces(uuid) {
  return facesList(`${FACES_API}/faces?media=${uuid}`);
}

function faceClusterUuid(face) {
  return face.cluster ? face.cluster.uuid : null;
}

// "0:42", "12:05", "1:02:05": a moment of a video, as its player shows it.
function faceTimeLabel(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  const s = String(total % 60).padStart(2, '0');
  const m = Math.floor(total / 60) % 60;
  const h = Math.floor(total / 3600);
  return h ? `${h}:${String(m).padStart(2, '0')}:${s}` : `${m}:${s}`;
}

// "8 months", "3 years": the person_age_months of a face as people say an
// age, the way the server says it on a person's timeline (age_label in
// people/services/ages.py).
const AGE_MONTHS_UNTIL_YEARS = 24;

function faceAgeLabel(months) {
  if (months == null) return '';
  if (months === 0) return gettext('Less than a month');
  if (months < AGE_MONTHS_UNTIL_YEARS) {
    return interpolate(ngettext('%(count)s month', '%(count)s months', months), { count: months }, true);
  }
  const years = Math.floor(months / 12);
  return interpolate(ngettext('%(count)s year', '%(count)s years', years), { count: years }, true);
}

function withCount(text, count) {
  return interpolate(text, { count }, true);
}

// The counts the people pages work out in the browser, as their templates
// render them: the dialogs, the person header and the review cards.
window.photosCountLabels = {
  photos(count) {
    return withCount(ngettext('%(count)s photo', '%(count)s photos', count), count);
  },
  faces(count) {
    return withCount(ngettext('%(count)s face', '%(count)s faces', count), count);
  },
  silhouettes(count) {
    return withCount(ngettext('%(count)s silhouette', '%(count)s silhouettes', count), count);
  },
  unnamedPerson(count) {
    return withCount(
      ngettext('Unnamed person with %(count)s photo', 'Unnamed person with %(count)s photos', count),
      count,
    );
  },
  unnamedPersonTaken(count) {
    return withCount(ngettext(
      'Unnamed person with %(count)s photo, the same person as another face here',
      'Unnamed person with %(count)s photos, the same person as another face here',
      count,
    ), count);
  },
  moreFaces(count) {
    return withCount(ngettext(
      '%(count)s more face of this group, closer to the rest, goes with the answer.',
      '%(count)s more faces of this group, closer to the rest, go with the answer.',
      count,
    ), count);
  },
};

function openInViewer(uuid, name, type, at) {
  window.dispatchEvent(new CustomEvent('open-file-viewer', {
    detail: { uuid, name, type, at: at == null ? null : at },
  }));
}

// Without a query, the named people then every other contact: a picker
// opened empty lists who can be picked.
function personsUrl(query) {
  const q = (query || '').trim();
  return q ? `${FACES_API}/persons?q=${encodeURIComponent(q)}` : `${FACES_API}/persons?include_contacts=true`;
}

// Names a cluster after the contact `person` (a uuid), or clears its name
// with null. Its faces of a photo the person is already in are folded into
// theirs by the server: a cluster emptied that way is gone, and the answer is
// then the person's own cluster, under another uuid.
function nameCluster(uuid, person) {
  return facesRequest(`${FACES_API}/clusters/${uuid}`, { method: 'PATCH', body: { person } });
}

// One after the other: a cluster may fold into the one named just before.
async function nameClusters(uuids, person) {
  const named = [];
  for (const uuid of uuids) named.push(await nameCluster(uuid, person));
  return named;
}

// Names faces after someone new. The contact is created in People first, then
// `assign(person)` says the faces are theirs and answers the uuid of the
// cluster they went to, whose cover becomes the contact's photo. That photo
// is best effort: the naming holds without it. Answers the contact, or null
// when `assign` answered no cluster: no face took the name.
async function nameAfterNewContact(name, assign) {
  const person = await facesRequest(PEOPLE_API, { method: 'POST', body: { display_name: name } });
  let cluster = null;
  try {
    cluster = await assign(person);
  } finally {
    // Nobody was named after them, refused or skipped: left in People, the
    // contact would be a stranger there, and a second try would make a
    // namesake. Deleting it also clears whatever part of a naming went
    // through before it failed.
    if (!cluster) {
      try {
        await facesRequest(`${PEOPLE_API}/${person.uuid}`, { method: 'DELETE' });
      } catch (_) {
        // What `assign` had to say is what there is to show.
      }
    }
  }
  if (!cluster) return null;
  try {
    await facesRequest(`${FACES_API}/clusters/${cluster}/use-cover-as-avatar`, { method: 'POST' });
  } catch (_) {
    // No face picture to give: the contact has no photo yet.
  }
  return person;
}

// What a merge may take in: every unnamed cluster, and one entry per named
// person - their largest cluster, the list being largest first - since the
// others of theirs are that same person already. Never the target, nor
// another cluster of the target's own person. `members` lists the clusters
// an entry stands for, and `photo_count` counts them all: every one of a
// named person's.
function mergeCandidates(clusters, target) {
  const byPerson = {};
  for (const c of clusters) {
    if (c.person) (byPerson[c.person.uuid] = byPerson[c.person.uuid] || []).push(c);
  }
  const seen = new Set(target.person ? [target.person.uuid] : []);
  return clusters
    .filter((c) => {
      if (c.uuid === target.uuid) return false;
      if (!c.person) return true;
      if (seen.has(c.person.uuid)) return false;
      seen.add(c.person.uuid);
      return true;
    })
    .map((c) => {
      const members = c.person ? byPerson[c.person.uuid] : [c];
      return {
        ...c,
        members: members.map((m) => m.uuid),
        photo_count: members.reduce((sum, m) => sum + m.photo_count, 0),
      };
    });
}

// The candidate a picked People card stands for: the one sharing a cluster
// with it.
function candidateForCard(candidates, card) {
  return candidates.find((c) => c.members.some((uuid) => card.clusters.includes(uuid))) || null;
}

// Which picked card a merge keeps: the first named one, else the first.
function mergeKeeper(cards) {
  return cards.find((card) => card.person) || cards[0] || null;
}

// The merge candidates a typed query keeps: the people whose name contains
// it, plus whatever is already picked so the selection never drops out of sight.
function filterMergeCandidates(clusters, query, selected) {
  const q = foldText(query).trim();
  if (!q) return clusters;
  return clusters.filter((c) => selected.includes(c.uuid) || foldText(c.person && c.person.name).includes(q));
}

window.photosFacesMixin = function photosFacesMixin() {
  return {
    facesSaving: false,
    clusterMenu: { open: false, x: 0, y: 0, cluster: null },
    nameDialog: { target: null, query: '', results: [], loading: false, saving: false },
    _nameGeneration: 0,
    facesDialog: {
      photo: null, faces: [], clusters: [], persons: [], results: null, query: '',
      loading: false, busy: false, picking: null, changed: false,
    },
    _facesGeneration: 0,
    mergeDialog: {
      target: null, clusters: [], selected: [], query: '', loading: false, saving: false, choices: null, person: null,
    },
    // Picking several People cards to merge them: their data-clusters keys.
    peoplePicking: false,
    peoplePicked: [],

    // Both read from the page each time: a sidebar navigation swaps the
    // content they are embedded in.
    facesEnabled() {
      return facesJson('photos-faces-enabled') === true;
    },

    // The card of the person or cluster on screen, or null.
    currentCluster() {
      return facesJson('photos-cluster-data');
    },

    notPersonLabel(name) {
      return name ? interpolate(gettext('Not %(name)s'), { name }, true) : gettext('Not this person');
    },

    // Rejected when no answer came: the content-loading veil must drop even
    // when the caller swallows the error.
    _reloadView(url = window.location.href) {
      return this.$ajax(url, { targets: ['photos-nav', 'photos-content'], focus: false }).catch((err) => {
        this.contentLoading = false;
        throw err;
      });
    },

    _peopleUrl() {
      return '/photos/people';
    },

    _isOnPageOf(card) {
      const current = this.currentCluster();
      return !!current && current.clusters[0] === card.clusters[0];
    },

    // ── Turning it on and off ───────────────────────────

    async setFacesEnabled(enabled) {
      this.facesSaving = true;
      try {
        await window.saveUserSetting('photos', 'faces_enabled', enabled);
        await this._reloadView(this._peopleUrl());
      } catch (_) {
        window.AppAlert.error(gettext('Could not change face grouping'));
      } finally {
        this.facesSaving = false;
      }
    },

    async turnFacesOff() {
      const ok = await AppDialog.confirm({
        title: gettext('Turn off face grouping'),
        message: gettext('Every face, every group of people and every face picture is deleted right away. Your photos and your contacts are not touched. Turning it back on reads your photos again from the start.'),
        okLabel: gettext('Turn off and delete'),
        okClass: 'btn-error',
        icon: 'power-off',
        iconClass: 'bg-error/10 text-error',
      });
      if (ok) await this.setFacesEnabled(false);
    },

    // ── Card menu and actions ───────────────────────────

    openClusterMenu(event, card, anchor) {
      let x = event.clientX;
      let y = event.clientY;
      if (anchor) {
        const rect = anchor.getBoundingClientRect();
        x = rect.right - CLUSTER_MENU_WIDTH;
        y = rect.bottom + 4;
      }
      x = Math.max(4, Math.min(x, window.innerWidth - CLUSTER_MENU_WIDTH - 4));
      y = Math.max(4, Math.min(y, window.innerHeight - CLUSTER_MENU_HEIGHT - 4));
      const cover = card.querySelector('img');
      const data = card.dataset;
      this.clusterMenu = {
        open: true,
        x,
        y,
        cluster: {
          uuid: data.cluster || null,
          clusters: (data.clusters || '').split(',').filter(Boolean),
          person: data.person
            ? { uuid: data.person, name: data.personName, url: data.personUrl }
            : null,
          hidden: data.hidden === '1',
          cover_url: cover ? cover.getAttribute('src') : null,
        },
      };
    },

    closeClusterMenu() {
      this.clusterMenu.open = false;
    },

    _patchClusters(card, body) {
      return Promise.all(card.clusters.map((uuid) => facesRequest(
        `${FACES_API}/clusters/${uuid}`, { method: 'PATCH', body },
      )));
    },

    async runClusterAction(action, card) {
      this.closeClusterMenu();
      if (document.activeElement) document.activeElement.blur();
      if (!card) return;
      const onItsPage = this._isOnPageOf(card);
      try {
        switch (action) {
          case 'hide':
          case 'show':
            await this._patchClusters(card, { is_hidden: action === 'hide' });
            await this._reloadView();
            break;
          case 'name':
            await this.openNameDialog(card);
            break;
          case 'avatar':
            // The first cluster of a person is the one whose cover stands
            // for them.
            await facesRequest(`${FACES_API}/clusters/${card.clusters[0]}/use-cover-as-avatar`, { method: 'POST' });
            window.AppAlert.success(
              interpolate(gettext('Contact photo of %(name)s updated'), { name: card.person.name }, true),
              { duration: 2500 },
            );
            break;
          case 'unname': {
            const ok = await AppDialog.confirm({
              title: gettext('Remove name'),
              message: interpolate(
                gettext('These faces are no longer %(name)s. The contact itself stays in People.'),
                { name: card.person.name },
                true,
              ),
              okLabel: gettext('Remove name'),
              okClass: 'btn-error',
              icon: 'user-minus',
              iconClass: 'bg-error/10 text-error',
            });
            if (!ok) return;
            await this._patchClusters(card, { person: null });
            await this._reloadView(onItsPage ? this._peopleUrl() : window.location.href);
            break;
          }
          case 'merge':
            await this.openMergeDialog(card);
            break;
          case 'ungroup': {
            const ok = await AppDialog.confirm({
              title: gettext('Ungroup'),
              message: gettext('This person leaves the list, and their faces stay out of automatic grouping. They wait in Review, under Unassigned, until you say who they are.'),
              okLabel: gettext('Ungroup'),
              okClass: 'btn-error',
              icon: 'ungroup',
              iconClass: 'bg-error/10 text-error',
            });
            if (!ok) return;
            await facesRequest(`${FACES_API}/clusters/${card.uuid}`, { method: 'DELETE' });
            await this._reloadView(onItsPage ? this._peopleUrl() : window.location.href);
            break;
          }
        }
      } catch (err) {
        window.AppAlert.error(err.message || gettext('Something went wrong'));
      }
    },

    // ── Naming dialog ───────────────────────────────────

    async openNameDialog(card) {
      const target = { ...card, clusters: card.clusters || [card.uuid] };
      this.nameDialog = { target, query: '', results: [], loading: false, saving: false };
      document.getElementById('name-person-dialog').showModal();
      await this.searchNames();
    },

    // Race-protected: an older answer never replaces a newer one.
    async searchNames() {
      const generation = ++this._nameGeneration;
      this.nameDialog.loading = true;
      try {
        const results = await facesRequest(personsUrl(this.nameDialog.query));
        if (generation === this._nameGeneration) this.nameDialog.results = results;
      } catch (_) {
        if (generation === this._nameGeneration) this.nameDialog.results = [];
      } finally {
        if (generation === this._nameGeneration) this.nameDialog.loading = false;
      }
    },

    // Offered unless a contact already has exactly that name.
    canCreateName() {
      const name = this.nameDialog.query.trim().toLowerCase();
      return !!name && !this.nameDialog.results.some((r) => r.name.toLowerCase() === name);
    },

    closeNameDialog() {
      document.getElementById('name-person-dialog').close();
    },

    async chooseName(person) {
      await this._name(async (target) => {
        await nameClusters(target.clusters, person.uuid);
        return person.uuid;
      });
    },

    async createName() {
      const name = this.nameDialog.query.trim();
      if (!name) return;
      await this._name(async (target) => {
        const person = await nameAfterNewContact(name, async (created) => {
          // The first cluster of a card is the one whose cover stands for it.
          const [first] = await nameClusters(target.clusters, created.uuid);
          return first.uuid;
        });
        return person.uuid;
      });
    },

    async _name(apply) {
      const target = this.nameDialog.target;
      if (!target) return;
      this.nameDialog.saving = true;
      try {
        const personUuid = await apply(target);
        this.closeNameDialog();
        // On the page of what was just named, follow it to its new name.
        await this._reloadView(
          this._isOnPageOf(target) ? `/photos?person=${encodeURIComponent(personUuid)}` : window.location.href,
        );
      } catch (err) {
        window.AppAlert.error(err.message || gettext('Could not name this person'));
      } finally {
        this.nameDialog.saving = false;
      }
    },

    // ── Merge dialog ────────────────────────────────────

    // `card` is what the others merge into: a named person (their largest
    // cluster takes the rest) or an unnamed cluster. `picked`, cards ticked
    // on the People grid, start selected.
    async openMergeDialog(card, picked = []) {
      this.mergeDialog = {
        target: card, clusters: [], selected: [], query: '', loading: true, saving: false, choices: null, person: null,
      };
      document.getElementById('merge-clusters-dialog').showModal();
      try {
        const clusters = await visibleClusters();
        const uuid = card.uuid || card.clusters[0];
        const target = clusters.find((c) => c.uuid === uuid) || { ...card, uuid };
        this.mergeDialog.target = target;
        this.mergeDialog.clusters = mergeCandidates(clusters, target);
        this.mergeDialog.selected = picked
          .map((other) => candidateForCard(this.mergeDialog.clusters, other))
          .filter(Boolean)
          .map((c) => c.uuid);
      } catch (err) {
        window.AppAlert.error(err.message || gettext('Could not load people'));
      } finally {
        this.mergeDialog.loading = false;
      }
    },

    visibleMergeClusters() {
      const { clusters, query, selected } = this.mergeDialog;
      return filterMergeCandidates(clusters, query, selected);
    },

    isMergeSelected(cluster) {
      return this.mergeDialog.selected.includes(cluster.uuid);
    },

    toggleMergeSelection(cluster) {
      const selected = this.mergeDialog.selected;
      this.mergeDialog.selected = selected.includes(cluster.uuid)
        ? selected.filter((uuid) => uuid !== cluster.uuid)
        : [...selected, cluster.uuid];
      // A new selection may name other people: ask again if it does.
      this.mergeDialog.choices = null;
      this.mergeDialog.person = null;
    },

    closeMergeDialog() {
      document.getElementById('merge-clusters-dialog').close();
    },

    async submitMerge() {
      const target = this.mergeDialog.target;
      if (!target || !this.mergeDialog.selected.length) return;
      this.mergeDialog.saving = true;
      // A named person stands for all of their clusters.
      const picked = new Set(this.mergeDialog.selected);
      const clusters = this.mergeDialog.clusters.filter((c) => picked.has(c.uuid)).flatMap((c) => c.members);
      const body = { clusters };
      if (this.mergeDialog.person) body.person = this.mergeDialog.person;
      try {
        await facesRequest(`${FACES_API}/clusters/${target.uuid}/merge`, { method: 'POST', body });
        this.closeMergeDialog();
        this.stopPickingPeople();
        await this._reloadView();
      } catch (err) {
        const persons = err.data && err.data.persons;
        if (persons && persons.length) {
          // Named after different people: the user picks the name to keep,
          // the one of the person merged into unless they say otherwise.
          this.mergeDialog.choices = persons;
          const own = target.person ? target.person.uuid : null;
          this.mergeDialog.person = (persons.find((p) => p.uuid === own) || persons[0]).uuid;
        } else {
          window.AppAlert.error(err.message || gettext('Could not merge'));
        }
      } finally {
        this.mergeDialog.saving = false;
      }
    },

    // ── Picking People cards to merge ───────────────────

    startPickingPeople() {
      this.peoplePicking = true;
      this.peoplePicked = [];
    },

    stopPickingPeople() {
      this.peoplePicking = false;
      this.peoplePicked = [];
    },

    isPeopleCardPicked(key) {
      return this.peoplePicked.includes(key);
    },

    togglePeopleCard(key) {
      this.peoplePicked = this.isPeopleCardPicked(key)
        ? this.peoplePicked.filter((k) => k !== key)
        : [...this.peoplePicked, key];
    },

    // The picked cards, read off the grid in the order they were picked.
    _pickedCards() {
      return this.peoplePicked
        .map((key) => document.querySelector(`#people-grid [data-clusters="${CSS.escape(key)}"]`))
        .filter(Boolean)
        .map((el) => ({
          uuid: el.dataset.cluster || null,
          clusters: el.dataset.clusters.split(',').filter(Boolean),
          person: el.dataset.person ? { uuid: el.dataset.person, name: el.dataset.personName } : null,
          cover_url: el.querySelector('img') ? el.querySelector('img').getAttribute('src') : null,
        }));
    },

    mergePickedPeople() {
      const cards = this._pickedCards();
      const keeper = mergeKeeper(cards);
      if (!keeper || cards.length < 2) return null;
      return this.openMergeDialog(keeper, cards.filter((card) => card !== keeper));
    },

    // ── "People in this photo" ──────────────────────────

    async openFacesDialog(photo) {
      this.closeCtxMenu();
      this.facesDialog = {
        photo, faces: [], clusters: [], persons: [], results: null, query: '',
        loading: true, busy: false, picking: null, changed: false,
      };
      document.getElementById('photo-faces-dialog').showModal();
      try {
        await this._loadFacesDialog();
      } catch (err) {
        window.AppAlert.error(err.message || gettext('Could not load the faces'));
      } finally {
        this.facesDialog.loading = false;
      }
    },

    async _loadFacesDialog() {
      const photo = this.facesDialog.photo;
      const [faces, clusters, persons] = await Promise.all([
        photoFaces(photo.uuid),
        visibleClusters(),
        facesRequest(personsUrl('')),
      ]);
      this.facesDialog.faces = faces;
      this.facesDialog.clusters = clusters;
      this.facesDialog.persons = persons;
    },

    // The visible cluster a face is in: null for a face in none, or in one
    // hidden from People.
    clusterOf(face) {
      const uuid = faceClusterUuid(face);
      return (uuid && this.facesDialog.clusters.find((c) => c.uuid === uuid)) || null;
    },

    facesDialogIsVideo() {
      return !!this.facesDialog.photo && this.facesDialog.photo.mediaType === 'video';
    },

    // When in the video a face was seen; empty for a photo's.
    faceTime(face) {
      return face.timestamp == null ? '' : faceTimeLabel(face.timestamp);
    },

    watchFace(face) {
      const video = this.facesDialog.photo;
      this.closeFacesDialog();
      openInViewer(video.uuid, video.name, video.type, face.timestamp);
    },

    // How old the face's person was on the photo, only next to their name:
    // empty when it cannot be told, or the row shows no name (a person
    // hidden from People reads "Hidden person").
    faceAge(face) {
      const cluster = this.clusterOf(face);
      if (!cluster || !cluster.person) return '';
      return faceAgeLabel(face.person_age_months);
    },

    faceLabel(face) {
      const cluster = this.clusterOf(face);
      if (cluster && cluster.person) return cluster.person.name;
      if (cluster) {
        return interpolate(
          ngettext('Unnamed, %(count)s photo', 'Unnamed, %(count)s photos', cluster.photo_count),
          { count: cluster.photo_count },
          true,
        );
      }
      if (face.cluster) return gettext('Hidden person');
      if (face.assignment === 'rejected') return gettext('Left out of grouping');
      if (face.assignment === 'hidden') return gettext('Hidden face');
      if (face.assignment === 'duplicate') {
        return this.facesDialogIsVideo() ? gettext('Already named in this video') : gettext('Already named in this photo');
      }
      return gettext('Not grouped yet');
    },

    // The other face of this photo that already is `person`, or null: picking
    // the person for `face` folds it into that one, the same person twice.
    facePersonTaken(face, person) {
      return this.facesDialog.faces.find(
        (f) => f.uuid !== face.uuid && !!f.person && f.person.uuid === person.uuid,
      ) || null;
    },

    // The same, for an unnamed cluster.
    faceClusterTaken(face, cluster) {
      return this.facesDialog.faces.find(
        (f) => f.uuid !== face.uuid && faceClusterUuid(f) === cluster.uuid,
      ) || null;
    },

    // Everyone but who the face already is; the people other faces of the
    // photo are come too, to say this face is them instead.
    pickablePersons(face) {
      const own = face.person ? face.person.uuid : null;
      const source = this.facesDialog.results || this.facesDialog.persons;
      return source.filter((p) => p.uuid !== own);
    },

    // Unnamed clusters, while no name is typed: someone who has no name yet.
    pickableClusters(face) {
      if (this.facesDialog.query.trim()) return [];
      return this.facesDialog.clusters.filter((c) => !c.person && c.uuid !== faceClusterUuid(face));
    },

    async searchFacePersons() {
      const query = this.facesDialog.query.trim();
      const generation = ++this._facesGeneration;
      if (!query) {
        this.facesDialog.results = null;
        return;
      }
      try {
        const results = await facesRequest(personsUrl(query));
        if (generation === this._facesGeneration) this.facesDialog.results = results;
      } catch (_) {
        if (generation === this._facesGeneration) this.facesDialog.results = [];
      }
    },

    canCreateFacePerson() {
      const name = this.facesDialog.query.trim().toLowerCase();
      const results = this.facesDialog.results || [];
      return !!name && !results.some((r) => r.name.toLowerCase() === name);
    },

    togglePicker(face) {
      const opening = this.facesDialog.picking !== face.uuid;
      this.facesDialog.picking = opening ? face.uuid : null;
      this.facesDialog.query = '';
      this.facesDialog.results = null;
    },

    async _correctFace(request) {
      this.facesDialog.busy = true;
      try {
        await request();
        await this._loadFacesDialog();
        this.facesDialog.picking = null;
        this.facesDialog.query = '';
        this.facesDialog.results = null;
        this.facesDialog.changed = true;
      } catch (err) {
        window.AppAlert.error(err.message || gettext('Could not correct the face'));
      } finally {
        this.facesDialog.busy = false;
      }
    },

    // Whose face it is: `body` names a cluster or a contact. Answers the face.
    _moveFace(face, body) {
      return facesRequest(`${FACES_API}/faces/${face.uuid}`, { method: 'PATCH', body });
    },

    confirmFace(face) {
      return this._correctFace(() => facesRequest(`${FACES_API}/faces/${face.uuid}/confirm`, { method: 'POST' }));
    },

    rejectFace(face) {
      return this._correctFace(() => facesRequest(`${FACES_API}/faces/${face.uuid}/reject`, { method: 'POST' }));
    },

    assignFace(face, cluster) {
      return this._correctFace(() => this._moveFace(face, { cluster: cluster.uuid }));
    },

    assignFaceToPerson(face, person) {
      return this._correctFace(() => this._moveFace(face, { person: person.uuid }));
    },

    newPersonForFace(face) {
      const name = this.facesDialog.query.trim();
      if (!name) return null;
      return this._correctFace(() => nameAfterNewContact(
        name,
        async (person) => faceClusterUuid(await this._moveFace(face, { person: person.uuid })),
      ));
    },

    // Someone who has no cluster yet, and no name either: the face starts
    // an unnamed cluster, confirmed.
    startCluster(face) {
      return this._correctFace(() => facesRequest(`${FACES_API}/clusters`, {
        method: 'POST',
        body: { face: face.uuid },
      }));
    },

    closeFacesDialog() {
      document.getElementById('photo-faces-dialog').close();
    },

    // A correction can move the photo in or out of the person on screen.
    facesDialogClosed() {
      if (this.facesDialog.changed && (this.currentCluster() || document.getElementById('people-grid'))) {
        this._reloadView();
      }
    },

    // ── A person's page ─────────────────────────────────

    async _faceInCurrentCluster(photo) {
      const current = this.currentCluster();
      if (!current) return null;
      const faces = await photoFaces(photo.uuid);
      return faces.find((f) => current.clusters.includes(faceClusterUuid(f))) || null;
    },

    async useAsCover(photo) {
      this.closeCtxMenu();
      try {
        const face = await this._faceInCurrentCluster(photo);
        if (face) await this._setCover(face.uuid, face.cluster.uuid);
      } catch (err) {
        window.AppAlert.error(err.message || gettext('Could not change the cover'));
      }
    },

    // A tile of a board (see face_tile.html) that may stand for the person
    // on screen: one of their faces, not already their cover.
    faceCoverable(face) {
      const current = this.currentCluster();
      return !!(face && face.cluster && current)
        && current.clusters.includes(face.cluster)
        && face.crop_url !== current.cover_url;
    },

    async useFaceAsCover(face) {
      if (!this.faceCoverable(face)) return;
      try {
        await this._setCover(face.uuid, face.cluster);
      } catch (err) {
        window.AppAlert.error(err.message || gettext('Could not change the cover'));
      }
    },

    async _setCover(faceUuid, clusterUuid) {
      await facesRequest(`${FACES_API}/clusters/${clusterUuid}`, {
        method: 'PATCH',
        body: { cover: faceUuid },
      });
      await this._offerCoverToContact(this.currentCluster().person, clusterUuid);
      await this._reloadView();
    },

    // The new cover of a named person may become their contact photo too:
    // at once when they have none, after asking when they do - it may be a
    // real photo, or a group address book's, seen by everyone in it.
    async _offerCoverToContact(person, clusterUuid) {
      if (!person) return;
      if (person.has_avatar) {
        const ok = await AppDialog.confirm({
          title: gettext('Update the contact photo too?'),
          message: interpolate(
            gettext('%(name)s already has a photo in People. Replace it with this face?'),
            { name: person.name },
            true,
          ),
          okLabel: gettext('Replace'),
          icon: 'circle-user-round',
        });
        if (!ok) return;
      }
      await facesRequest(`${FACES_API}/clusters/${clusterUuid}/use-cover-as-avatar`, { method: 'POST' });
      window.AppAlert.success(
        interpolate(gettext('Also the contact photo of %(name)s in People'), { name: person.name }, true),
        { duration: 2500 },
      );
    },

    async _rejectFace(photo) {
      const face = await this._faceInCurrentCluster(photo);
      if (!face) return;
      await facesRequest(`${FACES_API}/faces/${face.uuid}/reject`, { method: 'POST' });
    },

    async rejectFromCluster(photo) {
      this.closeCtxMenu();
      try {
        await this._rejectFace(photo);
        await this._reloadView();
      } catch (err) {
        window.AppAlert.error(err.message || gettext('Could not remove the photo'));
      }
    },

    // One photo after the other: each is read before its face is detached,
    // and a failure leaves the rest of the selection to go on.
    async rejectSelectionFromCluster() {
      this.closeSelectionMenu();
      if (!this.currentCluster() || this.selectionBusy) return;
      const uuids = this.selection.slice();
      this.selectionBusy = true;
      let failed = 0;
      for (const uuid of uuids) {
        try {
          await this._rejectFace({ uuid });
        } catch (_) {
          failed += 1;
        }
      }
      this.selectionBusy = false;
      if (failed) {
        window.AppAlert.error(
          interpolate(ngettext('Could not remove %(count)s photo', 'Could not remove %(count)s photos', failed), { count: failed }, true),
        );
      }
      await this._reloadView().catch((err) => {
        window.AppAlert.error(err.message || gettext('Could not refresh the page'));
      });
    },
  };
};

// The progress badge of the People tab: follows the analysis, and reloads
// the grid once every photo has been read.
window.facesProgress = function facesProgress(analyzed, total) {
  return {
    analyzed,
    total,
    _timer: null,

    init() {
      this._timer = setInterval(() => this.poll(), FACES_POLL_MS);
    },

    destroy() {
      clearInterval(this._timer);
    },

    async poll() {
      let status;
      try {
        status = await facesRequest(`${FACES_API}/faces/status`);
      } catch (_) {
        return;
      }
      // The total moves too: an upload or a deletion while the page is open.
      this.analyzed = status.analyzed;
      this.total = status.total;
      if (status.analyzed >= status.total) {
        clearInterval(this._timer);
        this.$ajax(window.location.href, { targets: ['photos-nav', 'photos-content'], focus: false });
      }
    },
  };
};

// ── Face boards ─────────────────────────────────────
// A board is a grid of face tiles the user picks from, then corrects in one
// go from the bar under it: the review queues, the hidden faces, a person's
// faces. Every correction goes through the batch endpoint, whose undo token
// the toast offers back.

const FACE_ACTIONS_BATCH = 500;
// The face menu's panel (w-56) and its tallest list of rows.
const FACE_MENU_WIDTH = 224;
const FACE_MENU_HEIGHT = 300;
const FACE_MENU_ID = 'photos-face-menu';

// "2 faces confirmed": one whole sentence per action, so a translation can
// put the count where its language wants it.
function faceDoneMessage(action, count) {
  let text;
  switch (action) {
    case 'confirm':
      text = ngettext('%(count)s face confirmed', '%(count)s faces confirmed', count);
      break;
    case 'reject':
      text = ngettext('%(count)s face taken out', '%(count)s faces taken out', count);
      break;
    case 'hide':
      text = ngettext('%(count)s face hidden', '%(count)s faces hidden', count);
      break;
    case 'unhide':
      text = ngettext('%(count)s face unhidden', '%(count)s faces unhidden', count);
      break;
    case 'assign':
    case 'split':
      text = ngettext('%(count)s face moved', '%(count)s faces moved', count);
      break;
    default:
      text = ngettext('%(count)s face corrected', '%(count)s faces corrected', count);
  }
  return interpolate(text, { count }, true);
}

// The bulk actions every face of the selection offers, in the registry's
// order. `lists` holds the registry's answer for each selected face.
function faceSelectionActions(lists) {
  if (!lists.length) return [];
  return lists[0].filter((action) => action.bulk && lists.every((list) => list.some((a) => a.id === action.id)));
}

// The cluster the faces a batch moved went to, or null when it moved none.
function batchCluster(result) {
  const moved = result ? result.changed.find((face) => face.cluster) : null;
  return moved ? moved.cluster.uuid : null;
}

// What the toast says once a batch is back. `target` names who the faces
// went to, for an assign or a split.
function faceBatchMessage(action, result, target) {
  const done = result.changed.length;
  const skipped = result.skipped.length;
  let message = '';
  if (done) {
    message = (action === 'assign' || action === 'split') && target
      ? interpolate(
        ngettext('%(count)s face moved to %(name)s', '%(count)s faces moved to %(name)s', done),
        { count: done, name: target },
        true,
      )
      : faceDoneMessage(action, done);
  }
  if (skipped) {
    const inPhoto = result.skipped.every((s) => s.reason === 'already_in_photo');
    const left = interpolate(
      inPhoto
        ? ngettext(
          '%(count)s face left as it was: another face of their photo is already in that group',
          '%(count)s faces left as they were: another face of their photo is already in that group',
          skipped,
        )
        : ngettext('%(count)s face left as it was', '%(count)s faces left as they were', skipped),
      { count: skipped },
      true,
    );
    message = message ? `${message}. ${left}` : left;
  }
  return message;
}

// The uuids of `uuids` from `from` to `to` included, in page order; empty
// when either is missing.
function faceRange(uuids, from, to) {
  const start = uuids.indexOf(from);
  const end = uuids.indexOf(to);
  if (start < 0 || end < 0) return [];
  return uuids.slice(Math.min(start, end), Math.max(start, end) + 1);
}

// The toast buttons of a batch's answer: Undo when something changed.
function faceBatchActions(undoTokens) {
  return undoTokens.length ? [{ label: gettext('Undo'), onClick: () => undoFaceBatch(undoTokens) }] : [];
}

// Several tokens are undone last first, each batch having saved its rows as
// the one before left them. The photosApp() root reloads the page once it
// hears the event: an undo can put faces back anywhere, and the board that
// asked may be gone by then. `restoredMessage(count)` words the toast.
async function undoBatches(endpoint, tokens, restoredMessage) {
  try {
    let restored = 0;
    for (const token of tokens.slice().reverse()) {
      const rows = await facesRequest(endpoint, { method: 'POST', body: { token } });
      restored += rows.length;
    }
    window.AppAlert.success(restoredMessage(restored), { duration: 2500 });
  } catch (err) {
    window.AppAlert.error(err.message || gettext('Could not undo'));
  }
  window.dispatchEvent(new CustomEvent('photos-faces-changed'));
}

function undoFaceBatch(tokens) {
  return undoBatches(`${FACES_API}/faces/undo`, tokens, (count) =>
    interpolate(ngettext('%(count)s face put back', '%(count)s faces put back', count), { count }, true),
  );
}

// Undoes a review card's answer about an unnamed cluster: the cluster goes
// back to unnamed (or visible), then the faces left out of it return. A
// contact the answer created stays in People.
async function undoClusterAnswer(cluster, answer, tokens) {
  try {
    await facesRequest(`${FACES_API}/clusters/${cluster}`, {
      method: 'PATCH',
      body: answer.hide ? { is_hidden: false } : { person: null },
    });
  } catch (err) {
    window.AppAlert.error(err.message || gettext('Could not undo'));
    window.dispatchEvent(new CustomEvent('photos-faces-changed'));
    return;
  }
  if (tokens.length) {
    await undoFaceBatch(tokens);
    return;
  }
  window.AppAlert.success(gettext('Put back'), { duration: 2500 });
  window.dispatchEvent(new CustomEvent('photos-faces-changed'));
}

// Spread into a board component, whose init() calls initFaceSelection().
// The board defines facesSettled(done, action), which takes the corrected
// faces off its own lists.
window.faceSelectionMixin = function faceSelectionMixin() {
  return {
    selectedFaces: [],
    // null while the registry has not answered for the whole selection.
    faceActions: [],
    faceBusy: false,
    assignDialog: { query: '', results: [], clusters: [], loading: false },
    _faceActionsCache: {},
    _faceActionsGeneration: 0,
    _assignGeneration: 0,
    _faceAnchor: null,
    faceMenu: { open: false, x: 0, y: 0, face: null },
    _faceMenuOpener: null,

    initFaceSelection() {
      this.$watch('selectedFaces', () => this._loadFaceActions());
    },

    // Every tile of the board, in page order.
    _faceUuids() {
      return Array.from(this.$root.querySelectorAll('[data-face-uuid]'), (el) => el.dataset.faceUuid);
    },

    isFaceSelected(uuid) {
      return this.selectedFaces.includes(uuid);
    },

    // Shift extends from the last face picked, as with photos.
    toggleFace(uuid, event) {
      const anchor = this._faceAnchor;
      if (event && event.shiftKey && anchor && anchor !== uuid && this.isFaceSelected(anchor)) {
        const range = faceRange(this._faceUuids(), anchor, uuid);
        if (range.length) {
          this.selectFaces(range);
          this._faceAnchor = uuid;
          return;
        }
      }
      if (this.isFaceSelected(uuid)) {
        this.selectedFaces = this.selectedFaces.filter((u) => u !== uuid);
        if (anchor === uuid) this._faceAnchor = null;
      } else {
        this.selectedFaces = this.selectedFaces.concat([uuid]);
        this._faceAnchor = uuid;
      }
    },

    selectFaces(uuids) {
      const added = uuids.filter((u) => !this.isFaceSelected(u));
      if (added.length) this.selectedFaces = this.selectedFaces.concat(added);
    },

    selectAllFaces() {
      this.selectFaces(this._faceUuids());
    },

    clearFaceSelection() {
      this.selectedFaces = [];
      this._faceAnchor = null;
    },

    // The board as the server holds it now, for a selection naming faces
    // that are gone.
    _reloadFaceBoard() {
      this.clearFaceSelection();
      this._faceActionsCache = {};
      return this.$ajax(window.location.pathname + window.location.search, {
        targets: ['photos-nav', 'photos-content'],
        focus: false,
      });
    },

    // A face of a video opens it at the moment the face was seen.
    openFacePhoto(face) {
      openInViewer(face.file, face.file_name, face.file_type, face.timestamp);
    },

    // ── Right-click menu ────────────────────────────────
    // The menu acts on the selection, as the bar does: a face outside it is
    // picked alone first, a face inside it speaks for all of it.

    openFaceMenu(event, face) {
      if (!this.isFaceSelected(face.uuid)) {
        this.selectedFaces = [face.uuid];
        this._faceAnchor = face.uuid;
      }
      this.faceMenu = {
        open: true,
        x: Math.max(4, Math.min(event.clientX, window.innerWidth - FACE_MENU_WIDTH - 4)),
        y: Math.max(4, Math.min(event.clientY, window.innerHeight - FACE_MENU_HEIGHT - 4)),
        face,
      };
      const tile = event.target && event.target.closest ? event.target.closest('[data-face-uuid]') : null;
      this._faceMenuOpener = tile ? tile.querySelector('button') : null;
      if (this.$nextTick) this.$nextTick(() => this._focusFaceMenu());
    },

    // The first row, or the list while its rows are loading: Tab reaches
    // them from there, not after every other tile of the board.
    _focusFaceMenu() {
      const panel = document.getElementById(FACE_MENU_ID);
      if (!panel || !this.faceMenu.open) return;
      const row = Array.from(panel.querySelectorAll('li > button, li > a')).find((el) => el.offsetParent !== null);
      const list = panel.querySelector('ul');
      if (row) row.focus();
      else if (list) {
        list.tabIndex = -1;
        list.focus();
      }
    },

    // Focus goes back to the tile only from inside the menu: a click
    // elsewhere keeps the focus it gave.
    closeFaceMenu() {
      this.faceMenu.open = false;
      const panel = document.getElementById(FACE_MENU_ID);
      const opener = this._faceMenuOpener;
      this._faceMenuOpener = null;
      if (opener && panel && panel.contains(document.activeElement)) opener.focus();
    },

    // The face the menu is about, or null when it speaks for several.
    faceMenuFace() {
      const face = this.faceMenu.face;
      return face && this.selectedFaces.length === 1 && this.selectedFaces[0] === face.uuid ? face : null;
    },

    openFaceMenuPhoto() {
      const face = this.faceMenuFace();
      this.closeFaceMenu();
      if (face) this.openFacePhoto(face);
    },

    // Asks the registry about the faces it has not answered for yet; the
    // generation drops an answer about a selection that changed since.
    async _loadFaceActions() {
      const uuids = this.selectedFaces.slice();
      const generation = ++this._faceActionsGeneration;
      const missing = uuids.filter((uuid) => !(uuid in this._faceActionsCache));
      if (missing.length) {
        this.faceActions = null;
        try {
          for (let i = 0; i < missing.length; i += FACE_ACTIONS_BATCH) {
            const data = await facesRequest(`${FACES_API}/faces/available-actions`, {
              method: 'POST',
              body: { uuids: missing.slice(i, i + FACE_ACTIONS_BATCH) },
            });
            Object.assign(this._faceActionsCache, data);
          }
        } catch (_) {
          if (generation === this._faceActionsGeneration) this.faceActions = [];
          return;
        }
      }
      if (generation !== this._faceActionsGeneration) return;
      this.faceActions = faceSelectionActions(uuids.map((uuid) => this._faceActionsCache[uuid] || []));
    },

    faceAllows(id) {
      return !this.faceBusy && (this.faceActions || []).some((a) => a.id === id);
    },

    runFaceAction(id) {
      if (!this.faceAllows(id)) return null;
      if (id === 'assign') return this.openAssignDialog();
      return this.applyFaceBatch({ action: id });
    },

    // Applies `batch` ({ action, data }) to `uuids`, the selection by
    // default. Returns the batch's answer, or null when it failed.
    async applyFaceBatch(batch, uuids = this.selectedFaces.slice(), target = null) {
      if (!uuids.length || this.faceBusy) return null;
      this.faceBusy = true;
      let result;
      try {
        result = await facesRequest(`${FACES_API}/faces/batch`, {
          method: 'POST',
          body: { ...batch, uuids },
        });
      } catch (err) {
        if (facesStale(err)) {
          window.AppAlert.error(gettext('Some of these faces changed in the meantime: the page now shows them as they are'));
          this._reloadFaceBoard();
        } else {
          window.AppAlert.error(err.message || gettext('Could not correct the faces'));
        }
        return null;
      } finally {
        this.faceBusy = false;
      }
      const changed = result.changed.map((face) => face.uuid);
      changed.forEach((uuid) => { delete this._faceActionsCache[uuid]; });
      const done = new Set(changed);
      this.selectedFaces = this.selectedFaces.filter((uuid) => !done.has(uuid));
      if (changed.length) this.facesSettled(changed, batch.action);
      const message = faceBatchMessage(batch.action, result, target);
      const actions = faceBatchActions(result.undo_token ? [result.undo_token] : []);
      if (!changed.length) {
        window.AppAlert.warning(message, { duration: 8000, actions });
      } else {
        window.AppAlert.success(message, { duration: 8000, actions });
      }
      return result;
    },

    // ── "Move to..." ─────────────────────────────────────

    async openAssignDialog() {
      this.assignDialog = { query: '', results: [], clusters: [], loading: true };
      document.getElementById('face-assign-dialog').showModal();
      try {
        const [results, clusters] = await Promise.all([
          facesRequest(personsUrl('')),
          visibleClusters({ unnamed: true }),
        ]);
        this.assignDialog.results = results;
        this.assignDialog.clusters = clusters;
      } catch (err) {
        window.AppAlert.error(err.message || gettext('Could not load people'));
      } finally {
        this.assignDialog.loading = false;
      }
    },

    async searchAssign() {
      const generation = ++this._assignGeneration;
      try {
        const results = await facesRequest(personsUrl(this.assignDialog.query));
        if (generation === this._assignGeneration) this.assignDialog.results = results;
      } catch (_) {
        if (generation === this._assignGeneration) this.assignDialog.results = [];
      }
    },

    canCreateAssign() {
      const name = this.assignDialog.query.trim().toLowerCase();
      return !!name && !this.assignDialog.results.some((r) => r.name.toLowerCase() === name);
    },

    closeAssignDialog() {
      document.getElementById('face-assign-dialog').close();
    },

    _assign(batch, target) {
      this.closeAssignDialog();
      return this.applyFaceBatch(batch, undefined, target);
    },

    assignToPerson(person) {
      return this._assign({ action: 'assign', data: { person: person.uuid } }, person.name);
    },

    // The selection is read before the contact is created: a batch with
    // nothing to send must not leave a contact behind.
    async assignToNewPerson() {
      const name = this.assignDialog.query.trim();
      const uuids = this.selectedFaces.slice();
      if (!name || !uuids.length || this.faceBusy) return null;
      this.closeAssignDialog();
      try {
        return await nameAfterNewContact(name, async (person) => batchCluster(
          await this.applyFaceBatch({ action: 'assign', data: { person: person.uuid } }, uuids, name),
        ));
      } catch (err) {
        window.AppAlert.error(err.message || gettext('Could not correct the faces'));
        return null;
      }
    },

    assignToCluster(cluster) {
      return this._assign({ action: 'assign', data: { cluster: cluster.uuid } }, gettext('an unnamed person'));
    },

    // Someone with no name yet: the faces start a cluster of their own.
    assignToSomeoneNew() {
      return this._assign({ action: 'split' }, gettext('someone new'));
    },
  };
};

// The options of the naming list: the suggested person first while nothing
// is typed, the contacts found, then "Add ... to People" unless a contact
// has exactly the typed name.
function reviewOptions(query, results, suggestion) {
  const name = (query || '').trim();
  const options = [];
  if (!name && suggestion) options.push({ kind: 'person', person: suggestion, suggested: true });
  for (const person of results) {
    if (!name && suggestion && person.uuid === suggestion.uuid) continue;
    options.push({ kind: 'person', person, suggested: false });
  }
  if (name && !results.some((p) => p.name.toLowerCase() === name.toLowerCase())) {
    options.push({ kind: 'create', name });
  }
  return options;
}

// `faces` without those in `done`, and how many are left of `total`.
function settleFaces(faces, total, done) {
  const gone = new Set(done);
  const kept = faces.filter((face) => !gone.has(face.uuid));
  return { faces: kept, total: total - (faces.length - kept.length) };
}

// A plain board: the faces embedded under `dataId` ({ faces, total }), each
// leaving once corrected, except by the actions in `stays`, which only
// change its assignment (a confirmed face stays on its person's page).
window.faceBoard = function faceBoard(dataId, { stays = [] } = {}) {
  return {
    ...window.faceSelectionMixin(),
    faces: [],
    total: 0,

    init() {
      const data = facesJson(dataId) || {};
      this.faces = data.faces || [];
      this.total = data.total || 0;
      this.initFaceSelection();
    },

    facesSettled(done, action) {
      if (stays.includes(action)) {
        const changed = new Set(done);
        this.faces = this.faces.map((face) => (changed.has(face.uuid) ? { ...face, assignment: 'confirmed' } : face));
        return;
      }
      const { faces, total } = settleFaces(this.faces, this.total, done);
      this.faces = faces;
      this.total = total;
      if (!faces.length && total > 0) {
        // The next faces were left out of the page.
        this.$ajax(window.location.pathname + window.location.search, {
          targets: ['photos-nav', 'photos-content'],
          focus: false,
        });
      }
    },
  };
};

// A person's silhouettes: the people found by their body the user said are
// `person` ({ uuid, name }), embedded under `dataId` ({ faces, total }) as a
// board of faces is. The picked ones are not them, someone else, or nobody
// to name; each leaves the board once answered.
window.silhouetteBoard = function silhouetteBoard(dataId, person) {
  return {
    ...window.faceSelectionMixin(),
    person,
    faces: [],
    total: 0,

    init() {
      const data = facesJson(dataId) || {};
      this.faces = data.faces || [];
      this.total = data.total || 0;
    },

    canAnswerSilhouettes() {
      return !this.faceBusy && this.selectedFaces.length > 0;
    },

    rejectSilhouettes() {
      return this.answerSilhouettes({ action: 'reject', data: { person: this.person.uuid } });
    },

    hideSilhouettes() {
      return this.answerSilhouettes({ action: 'hide' });
    },

    // Only the contacts with a face in the library: a person's photos are
    // listed through their faces.
    async openSilhouetteAssign() {
      this.assignDialog = { query: '', results: [], clusters: [], loading: true };
      document.getElementById('silhouette-assign-dialog').showModal();
      await this.searchAssign();
      this.assignDialog.loading = false;
    },

    silhouetteAssignOptions() {
      return this.assignDialog.results.filter((p) => p.photo_count > 0 && p.uuid !== this.person.uuid);
    },

    assignSilhouettes(target) {
      document.getElementById('silhouette-assign-dialog').close();
      return this.answerSilhouettes({ action: 'assign', data: { person: target.uuid } }, target.name);
    },

    // `batch` is { action, data }, applied to the selection.
    async answerSilhouettes(batch, target = null) {
      const uuids = this.selectedFaces.slice();
      if (!uuids.length || this.faceBusy) return null;
      this.faceBusy = true;
      let result;
      try {
        result = await facesRequest(`${FACES_API}/appearances/batch`, {
          method: 'POST',
          body: { ...batch, uuids },
        });
      } catch (err) {
        if (facesStale(err)) {
          window.AppAlert.error(gettext('Some of these people changed in the meantime: the page now shows them as they are'));
          this._reloadFaceBoard();
        } else {
          window.AppAlert.error(err.message || gettext('Could not save'));
        }
        return null;
      } finally {
        this.faceBusy = false;
      }
      const changed = result.changed.map((appearance) => appearance.uuid);
      const done = new Set(changed);
      this.selectedFaces = this.selectedFaces.filter((uuid) => !done.has(uuid));
      const settled = settleFaces(this.faces, this.total, changed);
      this.faces = settled.faces;
      this.total = settled.total;
      const message = outfitMessage(batch.action, result, target);
      const undo = result.undo_token;
      const actions = undo ? [{ label: gettext('Undo'), onClick: () => undoOutfitAnswer([undo]) }] : [];
      if (!changed.length) window.AppAlert.warning(message, { duration: 8000, actions });
      else window.AppAlert.success(message, { duration: 8000, actions });
      if (!this.faces.length && this.total > 0) {
        // The next ones were left out of the page.
        this.$ajax(window.location.pathname + window.location.search, {
          targets: ['photos-nav', 'photos-content'],
          focus: false,
        });
      }
      return result;
    },
  };
};

// What answering a review card sends, in order: `batch` steps go to the faces
// batch, `appearances` steps to the appearances one, a `cluster` step is a
// change to the card's cluster. `kept` and `left` are the uuids of the card's
// faces kept and left out; `answer` is who the kept ones are ({ person }, a
// contact's uuid), or { hide: true } for nobody to name. The faces left out
// are taken out of whatever group the answer settles, and otherwise left as
// they were: either way they come back on a later card.
function reviewSteps(card, kept, left, answer) {
  const steps = [];
  if (card.kind === 'outfit') return outfitSteps(card, kept, left, answer);
  if (card.kind === 'silhouette') return silhouetteSteps(card, kept, left, answer);
  if (card.kind === 'cluster') {
    // The whole cluster is named, its faces past the card's included.
    if (left.length) steps.push({ batch: { action: 'reject', uuids: left } });
    steps.push({ cluster: answer.hide ? { is_hidden: true } : { person: answer.person } });
    return steps;
  }
  if (answer.hide) {
    if (kept.length) steps.push({ batch: { action: 'hide', uuids: kept } });
    return steps;
  }
  if (card.kind === 'check' && answer.person === card.guess.uuid) {
    if (kept.length) steps.push({ batch: { action: 'confirm', uuids: kept } });
    if (left.length) steps.push({ batch: { action: 'reject', uuids: left } });
    return steps;
  }
  if (kept.length) {
    steps.push({ batch: { action: 'assign', uuids: kept, data: { person: answer.person } } });
  }
  return steps;
}

// The same for a card of people found by their body, whom their clothes say
// are its guess: their tiles are not faces, and go to their own batch.
function outfitSteps(card, kept, left, answer) {
  const steps = [];
  if (answer.hide) {
    if (kept.length) steps.push({ appearances: { action: 'hide', uuids: kept } });
    return steps;
  }
  if (answer.person === card.guess.uuid) {
    // The person the card showed: the server skips anyone suggested someone
    // else since the page loaded.
    const data = { person: card.guess.uuid };
    if (kept.length) steps.push({ appearances: { action: 'confirm', uuids: kept, data } });
    if (left.length) steps.push({ appearances: { action: 'reject', uuids: left, data } });
    return steps;
  }
  if (kept.length) {
    steps.push({ appearances: { action: 'assign', uuids: kept, data: { person: answer.person } } });
  }
  return steps;
}

// The same for a card of people nobody named, found by their body in one
// folder and dressed alike. Its guess is the person of their folder, not a
// suggestion: saying yes puts them with that person, and those left out are
// never asked about as them again.
function silhouetteSteps(card, kept, left, answer) {
  const steps = [];
  if (answer.hide) {
    if (kept.length) steps.push({ appearances: { action: 'hide', uuids: kept } });
    return steps;
  }
  const data = { person: answer.person };
  if (kept.length) steps.push({ appearances: { action: 'assign', uuids: kept, data } });
  if (card.guess && answer.person === card.guess.uuid && left.length) {
    steps.push({ appearances: { action: 'reject', uuids: left, data } });
  }
  return steps;
}

// "2 people confirmed": one whole sentence per action, as faceDoneMessage().
function outfitDoneMessage(action, count) {
  let text;
  switch (action) {
    case 'confirm':
      text = ngettext('%(count)s person confirmed', '%(count)s people confirmed', count);
      break;
    case 'reject':
      text = ngettext('%(count)s person set apart', '%(count)s people set apart', count);
      break;
    case 'hide':
      text = ngettext('%(count)s person hidden', '%(count)s people hidden', count);
      break;
    default:
      text = ngettext('%(count)s person answered', '%(count)s people answered', count);
  }
  return interpolate(text, { count }, true);
}

// What the toast says once an outfit card's answer is back.
function outfitMessage(action, result, target) {
  const done = result.changed.length;
  const skipped = result.skipped.length;
  let message = '';
  if (done) {
    message = action === 'assign' && target
      ? interpolate(
        ngettext('%(count)s person put with %(name)s', '%(count)s people put with %(name)s', done),
        { count: done, name: target },
        true,
      )
      : outfitDoneMessage(action, done);
  }
  // Named as someone the photo already shows: set apart from the card's guess.
  const isSetApart = (s) => s.reason === 'already_in_photo';
  const setApart = result.skipped.filter(isSetApart).length;
  const unchanged = result.skipped.filter((s) => !isSetApart(s));
  const parts = message ? [message] : [];
  if (setApart) {
    parts.push(interpolate(
      ngettext(
        '%(count)s person set apart: they are already in that photo',
        '%(count)s people set apart: they are already in that photo',
        setApart,
      ),
      { count: setApart },
      true,
    ));
  }
  if (unchanged.length) {
    const reasons = new Set(unchanged.map((s) => s.reason));
    const noFace = reasons.size === 1 && reasons.has('no_face');
    parts.push(interpolate(
      noFace
        ? ngettext(
          '%(count)s person left as they were: no photo shows their face yet',
          '%(count)s people left as they were: no photo shows their face yet',
          unchanged.length,
        )
        : ngettext('%(count)s person left as they were', '%(count)s people left as they were', unchanged.length),
      { count: unchanged.length },
      true,
    ));
  }
  return parts.join('. ');
}

// What a silhouette card says of its people: where they were found, and why
// they are asked about together.
// Each case comes twice, in a folder and at the top of the files, so a
// translation never has to glue a place onto a sentence.
function silhouetteSubtitle(card) {
  const count = card.total;
  const values = { count, folder: card.folder, name: card.guess ? card.guess.name : '' };
  let text;
  if (card.guess) {
    text = card.folder
      ? ngettext(
        '%(count)s person alone in their photo in %(folder)s, dressed like %(name)s there',
        '%(count)s people alone in their photo in %(folder)s, dressed like %(name)s there',
        count,
      )
      : ngettext(
        '%(count)s person alone in their photo at the top of your files, dressed like %(name)s there',
        '%(count)s people alone in their photo at the top of your files, dressed like %(name)s there',
        count,
      );
  } else if (card.alone && count === 1) {
    text = card.folder
      ? gettext('1 person alone in their photo in %(folder)s, without their face')
      : gettext('1 person alone in their photo at the top of your files, without their face');
  } else if (card.alone) {
    text = card.folder
      ? ngettext(
        '%(count)s person alone in their photo in %(folder)s, dressed alike',
        '%(count)s people alone in their photo in %(folder)s, dressed alike',
        count,
      )
      : ngettext(
        '%(count)s person alone in their photo at the top of your files, dressed alike',
        '%(count)s people alone in their photo at the top of your files, dressed alike',
        count,
      );
  } else {
    text = card.folder
      ? ngettext(
        '%(count)s person dressed alike in %(folder)s, without their face',
        '%(count)s people dressed alike in %(folder)s, without their face',
        count,
      )
      : ngettext(
        '%(count)s person dressed alike at the top of your files, without their face',
        '%(count)s people dressed alike at the top of your files, without their face',
        count,
      );
  }
  return interpolate(text, values, true);
}

// Puts an outfit card's answer back.
function undoOutfitAnswer(tokens) {
  return undoBatches(`${FACES_API}/appearances/undo`, tokens, (count) =>
    interpolate(ngettext('%(count)s person put back', '%(count)s people put back', count), { count }, true),
  );
}

// The review page: every group of faces waiting for an answer, one card each
// - an unnamed cluster, the faces the grouping put under a named person
// without being sure, or look-alike faces in no group - and the question of
// who they are. A click on a face leaves it out of the card's answer. The
// contact search belongs to the card whose name field is in use. Its own
// component, nested in photosApp(): a navigation away tears it down.
window.facesReview = function facesReview() {
  return {
    cards: [],
    // Unnamed clusters, and doubts and loose groups, past this page included.
    toName: 0,
    toCheck: 0,
    // The key of the card whose name field is in use.
    position: null,
    pickerOpen: false,
    query: '',
    results: [],
    active: 0,
    searching: false,
    // The key of the card being settled.
    saving: null,
    // The queue is being read again from the server.
    refreshing: false,
    // The card whose name field takes the keyboard next ({ key, scroll });
    // that field focuses itself and clears it.
    focusRequest: null,
    _searchGeneration: 0,
    _searchTimer: null,
    // With a mouse and a keyboard, the name field of the card at hand always
    // has the focus. On a touch screen, focusing it would open the keyboard
    // after every tap, so it only follows a keyboard answer.
    _keyboardFirst: true,

    init() {
      const data = facesJson('photos-review-data') || {};
      this.cards = (data.cards || []).map((card) => ({ ...card, excluded: [] }));
      this.toName = data.to_name || 0;
      this.toCheck = data.to_check || 0;
      this._keyboardFirst = !window.matchMedia || window.matchMedia('(pointer: fine)').matches;
      if (this.cards.length) this.searchReviewNames();
      if (this.cards.length && this._keyboardFirst) this._requestFocus(this.cards[0], false);
    },

    destroy() {
      clearTimeout(this._searchTimer);
    },

    // Mirrors _review_left_label() in photos/ui/views.py.
    leftLabel() {
      const parts = [];
      if (this.toName) {
        parts.push(interpolate(
          ngettext('%(count)s person to name', '%(count)s people to name', this.toName),
          { count: this.toName },
          true,
        ));
      }
      if (this.toCheck) {
        parts.push(interpolate(
          ngettext('%(count)s to check', '%(count)s to check', this.toCheck),
          { count: this.toCheck },
          true,
        ));
      }
      return parts.join(' · ');
    },

    // ── The faces ───────────────────────────────────────

    isExcluded(card, uuid) {
      return card.excluded.includes(uuid);
    },

    toggleExcluded(card, uuid) {
      card.excluded = this.isExcluded(card, uuid)
        ? card.excluded.filter((u) => u !== uuid)
        : card.excluded.concat([uuid]);
    },

    keptCount(card) {
      return card.faces.length - card.excluded.length;
    },

    // A face of a video opens it at the moment the face was seen.
    openFacePhoto(face) {
      openInViewer(face.file, face.file_name, face.file_type, face.timestamp);
    },

    // ── What a card says ────────────────────────────────

    // Doubts and outfits ask about one named person, and so do silhouettes
    // when their folder is mostly someone's.
    asksAboutGuess(card) {
      return card.kind === 'check' || card.kind === 'outfit' || (card.kind === 'silhouette' && !!card.guess);
    },

    // The tiles are people found by their body, not faces.
    asksAboutBodies(card) {
      return card.kind === 'outfit' || card.kind === 'silhouette';
    },

    question(card) {
      return this.asksAboutGuess(card)
        ? interpolate(gettext('Is this %(name)s?'), { name: card.guess.name }, true)
        : gettext('Who is this?');
    },

    subtitle(card) {
      let text;
      let count = card.total;
      if (card.kind === 'cluster') {
        count = card.photo_count;
        text = ngettext('%(count)s photo, grouped by likeness', '%(count)s photos, grouped by likeness', count);
      } else if (card.kind === 'check') {
        text = ngettext(
          '%(count)s face put with them without being sure',
          '%(count)s faces put with them without being sure',
          count,
        );
      } else if (card.kind === 'outfit') {
        text = ngettext(
          '%(count)s person wearing their clothes on photos taken the same day',
          '%(count)s people wearing their clothes on photos taken the same day',
          count,
        );
      } else if (card.kind === 'silhouette') {
        return silhouetteSubtitle(card);
      } else {
        text = ngettext('%(count)s face in no group', '%(count)s look-alike faces in no group', count);
      }
      return interpolate(text, { count }, true);
    },

    guessLabel(card) {
      if (!card.guess) return '';
      const name = card.guess.name;
      if (!this.asksAboutGuess(card)) return interpolate(gettext("It's %(name)s"), { name }, true);
      return this.keptCount(card)
        ? interpolate(gettext("Yes, it's %(name)s"), { name }, true)
        : interpolate(gettext('None of them is %(name)s'), { name }, true);
    },

    guessHint(card) {
      if (!this.asksAboutGuess(card)) return gettext('Looks like them');
      const kept = this.keptCount(card);
      const left = card.excluded.length;
      if (card.kind === 'outfit') {
        if (!kept) return gettext('Never suggests them again');
        return left
          ? interpolate(
            ngettext(
              'Confirms %(count)s person, not the %(left)s left out',
              'Confirms %(count)s people, not the %(left)s left out',
              kept,
            ),
            { count: kept, left },
            true,
          )
          : interpolate(ngettext('Confirms %(count)s person', 'Confirms %(count)s people', kept), { count: kept }, true);
      }
      if (card.kind === 'silhouette') {
        if (!kept) return gettext('Never asks about them again');
        return left
          ? interpolate(
            ngettext(
              'Puts %(count)s person with them, not the %(left)s left out',
              'Puts %(count)s people with them, not the %(left)s left out',
              kept,
            ),
            { count: kept, left },
            true,
          )
          : interpolate(
            ngettext('Puts %(count)s person with them', 'Puts %(count)s people with them', kept),
            { count: kept },
            true,
          );
      }
      if (!kept) return gettext('Takes them out of the group');
      return left
        ? interpolate(
          ngettext('Confirms %(count)s face, takes %(left)s out', 'Confirms %(count)s faces, takes %(left)s out', kept),
          { count: kept, left },
          true,
        )
        : interpolate(ngettext('Confirms %(count)s face', 'Confirms %(count)s faces', kept), { count: kept }, true);
    },

    // ── The answer ──────────────────────────────────────

    isActive(card) {
      return this.position === card.key;
    },

    // The typed name and the contacts found are the active card's only. An
    // outfit card only offers people with a face in the library: a person's
    // photos are listed through their faces, and a new contact has none.
    options(card) {
      const query = this.isActive(card) ? this.query : '';
      const options = reviewOptions(query, this.results, card.guess);
      if (!this.asksAboutBodies(card)) return options;
      return options.filter((o) => o.kind === 'person' && o.person.photo_count > 0);
    },

    noOptionsLabel(card) {
      return this.asksAboutBodies(card)
        ? gettext('Nobody with a face in your photos has this name.')
        : gettext('No contact yet: type a name to add one to People.');
    },

    // The contacts the picker lists: the guess has its own button.
    otherOptions(card) {
      const options = this.options(card);
      return options.length && options[0].suggested ? options.slice(1) : options;
    },

    // Where an option of otherOptions() sits in options(), for the keyboard.
    optionIndex(card, i) {
      const options = this.options(card);
      return i + (options.length && options[0].suggested ? 1 : 0);
    },

    // Every face left out of a person's doubtful ones is still an answer
    // about them: none of these is them. The same for an outfit card.
    guessRejectsAll(card) {
      return this.asksAboutGuess(card) && this.keptCount(card) === 0;
    },

    canAnswer(card) {
      return this.saving === null && (this.keptCount(card) > 0 || this.guessRejectsAll(card));
    },

    canPick(card, option) {
      return this.canAnswer(card) && (option.suggested || !this.guessRejectsAll(card));
    },

    // The card's field got the focus: it is the card at hand. The contact
    // list opens on a click, a typed letter or an arrow key, not on focus,
    // so tabbing through the cards leaves them uncovered.
    focusCard(card) {
      if (this.isActive(card)) return;
      const typed = this.query !== '';
      this.position = card.key;
      this.query = '';
      this.active = 0;
      this.pickerOpen = false;
      // The contacts found were for the other card's typed name.
      if (typed) this._searchSoon(0);
    },

    openPicker(card) {
      this.focusCard(card);
      this.pickerOpen = true;
    },

    closePicker() {
      this.pickerOpen = false;
    },

    typeName(card, value) {
      this.openPicker(card);
      this.query = value;
      this._searchSoon(250);
    },

    _requestFocus(card, scroll) {
      this.focusRequest = { key: card.key, scroll };
    },

    // Run by the field the request names, from its x-effect.
    focusField(el, scroll) {
      el.focus({ preventScroll: true });
      if (scroll) el.closest('section').scrollIntoView({ block: 'start', behavior: 'smooth' });
    },

    // A face clicked took the focus off the name field: give it back, so
    // Enter still answers the card.
    keepKeyboard(card) {
      if (this._keyboardFirst) this._requestFocus(card, false);
    },

    _sibling(card, step) {
      return this.cards[this.cards.indexOf(card) + step] || null;
    },

    // The keys of a card's name field: Enter answers, the arrows walk the
    // contacts, Tab and Shift+Tab go to the next and previous card, Alt+H
    // hides the card, Escape closes the contacts then clears the name.
    onKeydown(card, event) {
      if (event.altKey && event.code === 'KeyH') {
        event.preventDefault();
        this.hideCard(card, true);
        return;
      }
      switch (event.key) {
        case 'Enter':
          event.preventDefault();
          this.pickActive(card);
          break;
        case 'ArrowDown':
          event.preventDefault();
          this.moveActive(card, 1);
          break;
        case 'ArrowUp':
          event.preventDefault();
          this.moveActive(card, -1);
          break;
        case 'Escape':
          if (this.pickerOpen) this.closePicker();
          else if (this.query) this.query = '';
          break;
        case 'Tab': {
          const sibling = this._sibling(card, event.shiftKey ? -1 : 1);
          if (sibling) {
            event.preventDefault();
            this._requestFocus(sibling, true);
          }
          break;
        }
        default:
      }
    },

    _searchSoon(delay) {
      clearTimeout(this._searchTimer);
      this._searchTimer = setTimeout(() => this.searchReviewNames(), delay);
    },

    async searchReviewNames() {
      const generation = ++this._searchGeneration;
      this.searching = true;
      try {
        const results = await facesRequest(personsUrl(this.query));
        if (generation === this._searchGeneration) {
          this.results = results;
          this.active = 0;
        }
      } catch (_) {
        if (generation === this._searchGeneration) this.results = [];
      } finally {
        if (generation === this._searchGeneration) this.searching = false;
      }
    },

    moveActive(card, step) {
      if (!this.pickerOpen) {
        this.openPicker(card);
        return;
      }
      const count = this.options(card).length;
      if (count) this.active = (this.active + step + count) % count;
    },

    // Enter in a card's name field: the highlighted contact while the list
    // is open, otherwise the guess. Without a guess, a closed list opens
    // rather than answering with a contact nobody looked at.
    pickActive(card) {
      const options = this.options(card);
      const option = this.pickerOpen
        ? options[this.active]
        : options.find((o) => o.suggested);
      if (!option) {
        this.openPicker(card);
        return null;
      }
      return this.pick(card, option, true);
    },

    pick(card, option, fromKeyboard = false) {
      if (!this.canPick(card, option)) return null;
      const answer = option.kind === 'create'
        ? { create: true, name: option.name }
        : { person: option.person.uuid, name: option.person.name };
      return this._settle(card, answer, fromKeyboard);
    },

    pickGuess(card) {
      return card.guess ? this.pick(card, { kind: 'person', person: card.guess, suggested: true }) : null;
    },

    hideCard(card, fromKeyboard = false) {
      if (!this.keptCount(card)) return null;
      return this._settle(card, { hide: true }, fromKeyboard);
    },

    // Sends a card's steps in order, noting in `sent` what went through: how
    // many steps, the undo tokens, the first batch's answer and the cluster
    // the card's own became. Answers the uuid of the cluster the kept faces
    // ended up in, or null when no step says.
    async _send(card, steps, sent) {
      let cluster = null;
      for (const step of steps) {
        if (step.cluster) {
          const settled = await facesRequest(`${FACES_API}/clusters/${card.cluster}`, {
            method: 'PATCH',
            body: step.cluster,
          });
          sent.cluster = settled.uuid;
          cluster = settled.uuid;
        } else {
          const [url, body] = step.batch
            ? [`${FACES_API}/faces/batch`, step.batch]
            : [`${FACES_API}/appearances/batch`, step.appearances];
          const result = await facesRequest(url, { method: 'POST', body });
          if (result.undo_token) sent.undo.push(result.undo_token);
          if (!sent.main) sent.main = { action: body.action, result };
          if (step.batch && body.action === 'assign') cluster = batchCluster(result);
        }
        sent.steps += 1;
      }
      return cluster;
    },

    // Sends the answer; true once the card is settled and left the list. The
    // card that takes its place gets the keyboard. `answer` is { person, name },
    // { create: true, name } for someone to add to People first, or
    // { hide: true }.
    async _settle(card, answer, fromKeyboard = false) {
      if (this.saving !== null) return false;
      const faces = card.faces.map((face) => face.uuid);
      const left = faces.filter((uuid) => this.isExcluded(card, uuid));
      const kept = faces.filter((uuid) => !this.isExcluded(card, uuid));
      const sent = { steps: 0, undo: [], main: null, cluster: null };
      this.saving = card.key;
      try {
        if (answer.create) {
          const named = await nameAfterNewContact(answer.name, (person) => this._send(
            card, reviewSteps(card, kept, left, { person: person.uuid }), sent,
          ));
          if (!named) {
            // No face took the name: the card stays, read again from the server.
            this._announce(card, answer, sent);
            this._reloadQueue();
            return false;
          }
        } else {
          await this._send(card, reviewSteps(card, kept, left, answer), sent);
        }
      } catch (err) {
        if (facesStale(err)) {
          // The card names a face gone since: every answer on it would be
          // refused until the list is read again.
          window.AppAlert.error(gettext('This changed in the meantime: the list now shows what is left'));
          this._reloadQueue();
        } else {
          window.AppAlert.error(err.message || gettext('Could not save'));
          // What went through changed the card: start again from the server.
          if (sent.steps) this._reloadQueue();
        }
        return false;
      } finally {
        this.saving = null;
      }
      this._announce(card, answer, sent);
      const index = this.cards.indexOf(card);
      this.cards = this.cards.filter((c) => c !== card);
      if (card.kind === 'cluster') this.toName = Math.max(0, this.toName - 1);
      else this.toCheck = Math.max(0, this.toCheck - 1);
      if (this.isActive(card)) {
        this.position = null;
        this.query = '';
        this.pickerOpen = false;
      }
      // What was left out, and the cards past this page, come now.
      if (!this.cards.length) {
        this._reloadQueue();
        return true;
      }
      const next = this.cards[index] || this.cards[index - 1];
      if (fromKeyboard || this._keyboardFirst) this._requestFocus(next, true);
      return true;
    },

    // `sent` is what _send() noted of the answer.
    _announce(card, answer, sent) {
      const { main, undo } = sent;
      if (card.kind === 'cluster') {
        const named = answer.hide
          ? gettext('Hidden')
          : interpolate(gettext('Named %(name)s'), { name: answer.name }, true);
        // Folded into the cluster the person already had, the card's own is
        // gone: there is nothing left to take the name off.
        const folded = sent.cluster !== card.cluster;
        window.AppAlert.success(named, {
          duration: 8000,
          actions: folded
            ? []
            : [{ label: gettext('Undo'), onClick: () => undoClusterAnswer(card.cluster, answer, undo) }],
        });
        return;
      }
      if (!main) return;
      const outfit = this.asksAboutBodies(card);
      const message = outfit
        ? outfitMessage(main.action, main.result, answer.name)
        : faceBatchMessage(main.action, main.result, answer.name);
      const actions = outfit
        ? (undo.length ? [{ label: gettext('Undo'), onClick: () => undoOutfitAnswer(undo) }] : [])
        : faceBatchActions(undo);
      if (!main.result.changed.length) {
        window.AppAlert.warning(message, { duration: 8000, actions });
        return;
      }
      window.AppAlert.success(message, { duration: 8000, actions });
    },

    // A card being settled reloads the queue itself once it is the last.
    async refresh() {
      if (this.refreshing || this.saving !== null) return;
      this.refreshing = true;
      try {
        await this._reloadQueue();
      } catch (_) {
        window.AppAlert.error(gettext('Could not look for new faces'));
      } finally {
        this.refreshing = false;
      }
    },

    _reloadQueue() {
      return this.$ajax(window.location.pathname + window.location.search, {
        targets: ['photos-nav', 'photos-content'],
        focus: false,
      });
    },
  };
};
