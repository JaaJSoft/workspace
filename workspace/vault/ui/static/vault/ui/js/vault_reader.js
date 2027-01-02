// Turning what the server stores into what the browser may show.
//
// Two rules shape every function here, and both are security properties
// rather than preferences:
//
// 1. **A row is verified before it is read.** A signature that does not check
//    means the row leaves the listing entirely - not a partial render, not a
//    name shown "just to help identify it". The count is all that survives,
//    and the banner is built from it.
//
// 2. **The listing opens a name and a login, and an entry's notes are
//    opened once its panel is.** A password, an authenticator key or any
//    other secret field stays sealed until the moment it is copied or the
//    user asks to see it. `openField` is that moment, and it hands the value
//    back without keeping a copy itself. A caller that holds on to what it
//    opens - the notes or a reveal in the entry panel - keeps it only until
//    the panel closes, another entry is opened, or the vault locks: never on
//    a timer, and never past those three points.
window.vaultReader = (function () {
  const NAME_FIELD = 'name';
  const NOTES_FIELD = 'notes';
  const DESCRIPTION_FIELD = 'description';
  // What the listing is allowed to open. Deliberately a list rather than a
  // "not secret" test: adding a field to a type must not silently widen what
  // a listing decrypts.
  const LISTED_FIELDS = ['username'];

  // The name and the notes live in columns of their own rather than among the
  // entry's fields, and open under the same entry key and slot naming.
  function fieldCiphertext(row, fieldId) {
    if (fieldId === NAME_FIELD) return row.encrypted_name;
    if (fieldId === NOTES_FIELD) return row.encrypted_notes;
    return (row.fields || {})[fieldId];
  }

  async function openText(V, key, ciphertext, associatedData) {
    const plaintext = await V.open(key, V.fromBase64Url(ciphertext), associatedData);
    return new TextDecoder().decode(plaintext);
  }

  async function readEntry(session, vault, row) {
    const V = window.vaultCrypto;
    const fields = row.fields || {};
    const payload = V.entryMetadataPayload({
      entry_uuid: row.uuid,
      vault_uuid: row.vault,
      // The entry payload names its signer, not the vault's owner: in v2 a
      // member signs an entry they do not own, and this is where that shows.
      signer_account_uuid: session.accountUuid(),
      entry_type: row.type,
      folder_uuid: row.folder,
      encrypted_name: row.encrypted_name,
      encrypted_notes: row.encrypted_notes,
      key_version: row.key_version,
      entry_version: row.entry_version,
      is_favorite: row.is_favorite,
      tag_uuids: row.tags || [],
      fields: fields,
    });
    await session.verifyRecord(payload, row.metadata_sig, 'entry-metadata');

    const key = await session.openEntryKey(vault, row.uuid);
    const entry = {
      uuid: row.uuid,
      type: row.type,
      folder: row.folder,
      tags: row.tags || [],
      favorite: row.is_favorite,
      trashed: !!row.deleted_at,
      deletedAt: row.deleted_at,
      modified: row.updated_at,
      created: row.created_at,
      // Which fields the row carries, so the browser can tell a login with no
      // authenticator key from one that has one without opening either.
      fieldIds: Object.keys(fields),
      name: await openText(V, key, row.encrypted_name, V.AD.entryFieldAd(row.uuid, NAME_FIELD)),
      username: '',
    };
    for (const fieldId of LISTED_FIELDS) {
      if (fields[fieldId]) {
        entry[fieldId] = await openText(
          V, key, fields[fieldId], V.AD.entryFieldAd(row.uuid, fieldId)
        );
      }
    }
    return entry;
  }

  async function readFolder(session, vault, row) {
    const V = window.vaultCrypto;
    const payload = V.folderMetadataPayload({
      folder_uuid: row.uuid,
      vault_uuid: row.vault,
      signer_account_uuid: session.accountUuid(),
      parent_uuid: row.parent,
      encrypted_name: row.encrypted_name,
      position: row.position,
    });
    await session.verifyRecord(payload, row.metadata_sig, 'folder-metadata');
    const key = await session.openVaultKey(vault);
    return {
      uuid: row.uuid,
      parent: row.parent,
      position: row.position,
      // Kept so a rename can ask whether this signature may be re-signed.
      metadata_sig: row.metadata_sig,
      // Kept so a rename can tell a folder edited since its dialog opened.
      updated_at: row.updated_at,
      name: await openText(V, key, row.encrypted_name, V.AD.folderFieldAd(row.uuid, NAME_FIELD)),
    };
  }

  async function readTag(session, vault, row) {
    const V = window.vaultCrypto;
    const payload = V.tagMetadataPayload({
      tag_uuid: row.uuid,
      vault_uuid: row.vault,
      signer_account_uuid: session.accountUuid(),
      encrypted_name: row.encrypted_name,
      color: row.color,
    });
    await session.verifyRecord(payload, row.metadata_sig, 'tag-metadata');
    const key = await session.openVaultKey(vault);
    return {
      uuid: row.uuid,
      color: row.color,
      metadata_sig: row.metadata_sig,
      name: await openText(V, key, row.encrypted_name, V.AD.tagFieldAd(row.uuid, NAME_FIELD)),
    };
  }

  const isUnsupported = (err) => !!err && err.name === 'UnsupportedAlgorithmError';

  // One failed row must not cost the others their listing, so each is read on
  // its own and a failure is counted. A lock is not tampering. Neither is a
  // row written by a newer build: calling it tampered would accuse the server
  // of what is only an old tab.
  async function readAll(rows, read) {
    const results = [];
    const verifiedRows = [];
    let tamperedCount = 0;
    let unsupportedCount = 0;
    for (const row of rows) {
      try {
        results.push(await read(row));
        verifiedRows.push(row);
      } catch (err) {
        if (err && err.reason === 'locked') throw err;
        if (isUnsupported(err)) unsupportedCount += 1;
        else tamperedCount += 1;
      }
    }
    return {
      rows: results,
      // The raw rows that verified. Anything that re-signs builds from these
      // and only these: re-signing a row that failed would put the account's
      // signature on whatever the server wrote into it.
      verifiedRows: verifiedRows,
      tamperedCount: tamperedCount,
      unsupportedCount: unsupportedCount,
    };
  }

  // A vault's own metadata: verified, then its name opened. Both screens
  // read a vault this way, and the three degraded outcomes below are the
  // reason it is one function - a second copy would drift on which of them
  // still shows a name.
  async function readVault(session, row) {
    const V = window.vaultCrypto;
    // No key for this account: nothing of the vault can be shown, so its
    // signature has nothing to vouch for. An owner whose identity was reset
    // lands here, and the signature of the old identity would otherwise
    // fail against the new one and read as tampering.
    if (!row.wrapped_key) {
      return Object.assign({}, row, { unopenable: true, name: '', description: '' });
    }
    const payload = V.vaultMetadataPayload(
      Object.assign({}, row, { vault_uuid: row.uuid })
    );
    try {
      await session.verifyVaultMetadata(payload, row.metadata_sig);
    } catch (err) {
      // A lock landing mid-listing fails this the same way a forged signature
      // does, and the tamper alert is the one message the user is told to act
      // on rather than retry - so it must never stand in for an idle timeout.
      if (err && err.reason === 'locked') throw err;
      // Written by a newer build: not a forged signature, so it must not
      // stand in the same banner as one.
      if (isUnsupported(err)) {
        return Object.assign({}, row, { unsupported: true, name: '', description: '' });
      }
      // Signed by nobody the account trusts: never shown with a name that
      // came along for the ride.
      return Object.assign({}, row, { tampered: true, name: '', description: '' });
    }
    try {
      const metaKey = await session.openVaultKey(row);
      return Object.assign({}, row, {
        name: await openText(
          V, metaKey, row.encrypted_name, V.AD.vaultFieldAd(row.uuid, NAME_FIELD)
        ),
        // Every vault written before the field was offered stores an empty
        // string, and opening one would throw where nothing is wrong.
        description: row.encrypted_description
          ? await openText(
              V, metaKey, row.encrypted_description,
              V.AD.vaultFieldAd(row.uuid, DESCRIPTION_FIELD)
            )
          : '',
      });
    } catch (err) {
      if (err && err.reason === 'locked') throw err;
      if (isUnsupported(err)) {
        return Object.assign({}, row, { unsupported: true, name: '', description: '' });
      }
      // Localised the same way a bad signature is: one row loses its name and
      // the rest of the listing keeps going.
      return Object.assign({}, row, { unreadable: true, name: '', description: '' });
    }
  }

  return {
    readVault: readVault,
    // Whether readVault gave the vault up: it then has an empty name and
    // nothing vouches for its columns, so it is neither opened nor re-signed.
    isDegraded: function (vault) {
      return !!(
        vault
        && (vault.tampered || vault.unopenable || vault.unreadable || vault.unsupported)
      );
    },
    readEntries: function (session, vault, rows) {
      return readAll(rows, function (row) { return readEntry(session, vault, row); });
    },
    readFolders: function (session, vault, rows) {
      return readAll(rows, function (row) { return readFolder(session, vault, row); });
    },
    readTags: function (session, vault, rows) {
      return readAll(rows, function (row) { return readTag(session, vault, row); });
    },

    // Everything a vault holds, read: its folders, its tags and its entries,
    // the trashed ones with the rest. `rows` is every entry row as listed.
    // The trash is a view over rows the vault already holds: reaching for it
    // must not cost a round trip, and restoring an entry must not have to
    // reconcile two listings.
    readContents: async function (session, vault) {
      const api = window.vaultApi;
      const reader = window.vaultReader;
      const [folderRows, tagRows, liveRows, trashedRows] = await Promise.all([
        api.listFolders(vault.uuid),
        api.listTags(vault.uuid),
        api.listEntries(vault.uuid),
        api.listTrash(vault.uuid),
      ]);
      const rows = liveRows.concat(trashedRows);
      return {
        rows: rows,
        // Every folder and tag the server listed, opened or not.
        listedUuids: folderRows.concat(tagRows).map(function (row) { return row.uuid; }),
        folders: await reader.readFolders(session, vault, folderRows),
        tags: await reader.readTags(session, vault, tagRows),
        entries: await reader.readEntries(session, vault, rows),
      };
    },

    // The other half of lazy decryption: one field, opened when it is asked
    // for, handed straight to the caller. Nothing here stores it.
    openField: async function (session, vault, row, fieldId) {
      const V = window.vaultCrypto;
      const ciphertext = fieldCiphertext(row, fieldId);
      if (!ciphertext) return '';
      const key = await session.openEntryKey(vault, row.uuid);
      return openText(V, key, ciphertext, V.AD.entryFieldAd(row.uuid, fieldId));
    },
  };
})();
