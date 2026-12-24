// Second bundle, loaded on demand. Everything here serves onboarding and
// password rotation only; none of it may ever land on the unlock path, where
// the main bundle has a 75 KB gzipped budget. The strength estimator those
// screens also need is the shared password-strength bundle under common.
import { jsPDF } from 'jspdf';

// The emergency kit is the only recovery path: lose the recovery key and the
// vault is unrecoverable by design. It is built here, in the page, so the
// value never reaches the server - a server-side PDF pipeline would break the
// whole promise, which is why test_secret_never_posted.py exists.
//
// Every word of the sheet comes from the caller (emergency_kit.js): no
// translation is extracted from this file. The built-in PDF fonts only hold
// the characters of Windows-1252, so a language written with others needs a
// font embedded here first.
export function buildEmergencyKitPdf({ title, details, keyLabel, key, warning }) {
  const doc = new jsPDF();
  doc.setFontSize(18);
  doc.text(title, 20, 25);
  doc.setFontSize(11);
  let y = 40;
  for (const line of [...details, keyLabel]) {
    doc.text(line, 20, y);
    y += 8;
  }
  doc.setFont('courier', 'normal');
  doc.text(key, 20, y + 4);
  doc.setFont('helvetica', 'normal');
  y += 20;
  for (const line of doc.splitTextToSize(warning, 170)) {
    doc.text(line, 20, y);
    y += 8;
  }
  return doc.output('blob');
}

window.vaultOnboardingTools = { buildEmergencyKitPdf };
