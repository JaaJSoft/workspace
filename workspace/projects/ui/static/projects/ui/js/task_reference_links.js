// Task references (WR-42) in the markdown editor: one naming a task the reader
// can open is drawn as a link to it, one they cannot open stays plain text,
// like one naming no task. The links are decorations of the view: the
// markdown keeps the reference as it was typed.
//
// Wired by files/ui/viewers/markdown_viewer.html:
//   createTaskReferenceLinks({ $prose, Plugin, Decoration, DecorationSet,
//     resolver: createReferenceResolver(listUrl) })(crepe.editor)

// What reads as a reference in running text. Its server twin is
// REFERENCE_IN_TEXT_RE (projects/services/reference_links.py): uppercase keys
// only, nothing glued before (a path, an anchor, a mention) or after it.
const REFERENCE_RE =
  /(?<![\p{L}\p{N}_/#@.-])([A-Z][A-Z0-9]{1,9})-([0-9]{1,9})(?![\p{L}\p{N}_/-]|\.[\p{L}\p{N}_])/gu;
// An address typed out: a query value in it is no task.
const URL_RE = /(?:https?:\/\/|www\.)\S+/giu;

// References asked for in one request, so its address stays short.
const BATCH_SIZE = 100;
// A burst of typing asks the server once it pauses.
const RESOLVE_DELAY_MS = 400;
const RESOLVED = 'taskReferencesResolved';

// WR-042 and WR-42 name the same task.
export function canonicalReference(key, number) {
  return key + '-' + String(parseInt(number, 10));
}

// The references of *text*: [{ reference, from, to }], offsets into *text*.
export function referencesInText(text) {
  const found = [];
  for (const match of (text || '').matchAll(REFERENCE_RE)) {
    found.push({
      reference: canonicalReference(match[1], match[2]),
      from: match.index,
      to: match.index + match[0].length,
    });
  }
  return found;
}

// Which references the reader can open, asked of the task list
// (GET /api/v1/projects/tasks?reference=...). `known` maps each reference
// asked for to its task, or to null when it names none the reader can open.
// A request that fails leaves its references unknown, asked again next time.
export function createReferenceResolver(listUrl, fetchImpl = (...args) => fetch(...args)) {
  const known = new Map();
  return {
    known,
    async resolve(references) {
      const missing = [...new Set(references)].filter((reference) => !known.has(reference));
      for (let start = 0; start < missing.length; start += BATCH_SIZE) {
        const batch = missing.slice(start, start + BATCH_SIZE);
        const params = new URLSearchParams({
          reference: batch.join(','),
          include_archived: 'true',
          limit: '1000',
        });
        let tasks;
        try {
          const response = await fetchImpl(listUrl + '?' + params.toString(), {
            credentials: 'same-origin',
            headers: { Accept: 'application/json' },
          });
          if (!response.ok) continue;
          tasks = await response.json();
        } catch (e) {
          continue;
        }
        for (const reference of batch) known.set(reference, null);
        for (const task of tasks) known.set(task.reference, task);
      }
      return known;
    },
  };
}

// The references of a document, outside code, links and addresses:
// [{ reference, from, to }], positions in the document. Each textblock is
// read whole, so formatting does not split a word: WR-42 followed by a bold
// "x" is the word WR-42x, not a reference.
export function referencesInDoc(doc) {
  const found = [];
  doc.descendants((node, pos) => {
    if (node.type.spec.code) return false;
    if (!node.isTextblock) return true;
    // One character per position: a text node is as long as its text, any
    // other inline node is one position, read as a line break.
    let text = '';
    const excluded = [];
    node.forEach((child, offset) => {
      text += child.isText ? child.text : '\n';
      if (child.marks.some((mark) => mark.type.spec.code || mark.type.name === 'link')) {
        excluded.push([offset, offset + child.nodeSize]);
      }
    });
    // Addresses are blanked out, offsets kept: nothing in one can match. The
    // blank is a word character, as the address's first letter was, so a
    // reference glued to its start stays glued.
    text = text.replace(URL_RE, (address) => '_'.repeat(address.length));
    for (const hit of referencesInText(text)) {
      if (excluded.some(([from, to]) => hit.from < to && from < hit.to)) continue;
      found.push({ reference: hit.reference, from: pos + 1 + hit.from, to: pos + 1 + hit.to });
    }
    return false;
  });
  return found;
}

export function createTaskReferenceLinks({ $prose, Plugin, Decoration, DecorationSet, resolver }) {
  function decorate(doc) {
    const decorations = [];
    for (const hit of referencesInDoc(doc)) {
      const task = resolver.known.get(hit.reference);
      if (!task) continue;
      decorations.push(
        Decoration.inline(hit.from, hit.to, {
          nodeName: 'a',
          href: task.url,
          class: 'task-reference',
          title: task.title,
          'data-task': task.uuid,
        }),
      );
    }
    return DecorationSet.create(doc, decorations);
  }

  const plugin = $prose(() => new Plugin({
    state: {
      init: (config, state) => decorate(state.doc),
      apply(tr, decorations, oldState, newState) {
        if (tr.docChanged || tr.getMeta(RESOLVED)) return decorate(newState.doc);
        return decorations;
      },
    },
    props: {
      decorations(state) {
        return this.getState(state);
      },
      handleDOMEvents: {
        // A link inside an editable note only moves the caret, as Milkdown's
        // own links do; Ctrl or Cmd opens it. A read-only note follows it.
        click(view, event) {
          const link = event.target.closest && event.target.closest('a.task-reference');
          if (!link || !view.editable || !(event.ctrlKey || event.metaKey)) return false;
          event.preventDefault();
          window.open(link.getAttribute('href'), '_blank', 'noopener');
          return true;
        },
      },
    },
    view(editorView) {
      let timer = null;
      let destroyed = false;
      function resolveReferences() {
        const references = referencesInDoc(editorView.state.doc).map((hit) => hit.reference);
        if (!references.some((reference) => !resolver.known.has(reference))) return;
        resolver.resolve(references).then(() => {
          if (!destroyed) editorView.dispatch(editorView.state.tr.setMeta(RESOLVED, true));
        });
      }
      resolveReferences();
      return {
        update(view, previous) {
          if (view.state.doc === previous.doc) return;
          clearTimeout(timer);
          timer = setTimeout(resolveReferences, RESOLVE_DELAY_MS);
        },
        destroy() {
          destroyed = true;
          clearTimeout(timer);
        },
      };
    },
  }));

  return (editor) => editor.use(plugin);
}
