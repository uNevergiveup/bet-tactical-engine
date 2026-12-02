/**
 * Google Apps Script — Webhook de sincronización automática PREMATCH -> Google Sheets
 *
 * Instalación (1 minuto, sin Google Cloud):
 * 1. Abre tu libro de Google Sheets:
 *    https://docs.google.com/spreadsheets/d/1vq8pyjDPh0VyYBEWNqnnACFUmKMfBrXEMm-rGaSshXA/edit
 * 2. Menú: Extensiones -> Apps Script.
 * 3. Borra el contenido de Código.gs y pega este archivo completo.
 * 4. (Opcional recomendado) Cambia SHARED_TOKEN por una clave secreta propia
 *    y pon el mismo valor en config/.env como GSHEETS_WEBHOOK_TOKEN=...
 * 5. Clic en "Implementar" -> "Nueva implementación" -> Tipo: "Aplicación web":
 *      - Ejecutar como: "Yo"
 *      - Quién tiene acceso: "Cualquier persona"
 * 6. Autoriza los permisos y copia la URL terminada en /exec.
 * 7. Añade en config/.env:
 *      GSHEETS_WEBHOOK_URL=https://script.google.com/macros/s/.../exec
 *      GSHEETS_WEBHOOK_TOKEN=tu_clave_secreta
 */

const SHARED_TOKEN = ""; // Opcional: pon un secreto y repítelo en GSHEETS_WEBHOOK_TOKEN

function doGet() {
  return ContentService
    .createTextOutput(JSON.stringify({ ok: true, service: "prematch_sheets_sync" }))
    .setMimeType(ContentService.MimeType.JSON);
}

function doPost(e) {
  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    const raw = (e && e.postData && e.postData.contents) ? e.postData.contents : "{}";
    const payload = JSON.parse(raw);

    if (SHARED_TOKEN && String(payload.token || "") !== SHARED_TOKEN) {
      return _jsonResponse({ ok: false, error: "UNAUTHORIZED" });
    }

    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const auditName = payload.audit_sheet || "Picks_y_Candidatos";
    const userName = payload.user_sheet || "Vista_Prefinalistas";

    const auditResult = _upsertAuditSheet(ss, auditName, payload.audit_rows || []);
    const userResult = _upsertUserSheet(ss, userName, payload.user_rows || []);

    return _jsonResponse({
      ok: true,
      audit: auditResult,
      user: userResult
    });
  } catch (err) {
    return _jsonResponse({ ok: false, error: String(err && err.stack ? err.stack : err) });
  } finally {
    lock.releaseLock();
  }
}

function _jsonResponse(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function _norm(v) {
  return String(v === null || v === undefined ? "" : v).trim().toLowerCase();
}

function _resolveFormulas(values, rowNum) {
  return values.map(function (v) {
    if (typeof v === "string" && v.indexOf("{ROW}") !== -1) {
      return v.replace(/\{ROW\}/g, String(rowNum));
    }
    return v;
  });
}

function _upsertAuditSheet(ss, sheetName, rows) {
  if (!rows.length) {
    return { inserted: 0, updated: 0 };
  }
  const sheet = ss.getSheetByName(sheetName);
  if (!sheet) {
    throw new Error("SHEET_NOT_FOUND:" + sheetName);
  }

  const lastRow = sheet.getLastRow();
  let maxId = 0;
  const existingIndex = {};

  if (lastRow >= 2) {
    const existing = sheet.getRange(2, 1, lastRow - 1, 26).getValues();
    for (let i = 0; i < existing.length; i++) {
      const r = existing[i];
      const idNum = Number(r[0]);
      if (!isNaN(idNum) && idNum > maxId) {
        maxId = idNum;
      }
      // Dedup key: lote (col D=3) | fixture_id (col E=4) | market (col K=10) | selection (col L=11) | origin_tag
      const subestado = String(r[16] || "");
      const archivo = String(r[25] || "");
      const originTag = (subestado.indexOf("[Python") !== -1 || archivo.indexOf("prefinalistas_quant_auto") !== -1)
        ? "python"
        : "llm";
      const key = [
        _norm(r[3]),
        _norm(r[4]),
        _norm(r[10]),
        _norm(r[11]),
        originTag
      ].join("|");
      existingIndex[key] = i + 2;
    }
  }

  let inserted = 0;
  let updated = 0;

  for (let i = 0; i < rows.length; i++) {
    const item = rows[i];
    const mf = item.match_fields || {};
    const key = [
      _norm(mf.lote),
      _norm(mf.fixture_id),
      _norm(mf.market),
      _norm(mf.selection),
      _norm(mf.origin_tag)
    ].join("|");

    const foundRow = existingIndex[key];
    if (foundRow) {
      const updates = item.update_on_match || {};
      const colKeys = Object.keys(updates);
      for (let c = 0; c < colKeys.length; c++) {
        const colIdx = Number(colKeys[c]); // 1-based column index
        const val = updates[colKeys[c]];
        if (colIdx >= 1 && colIdx <= 26 && val !== "" && val !== null && val !== undefined) {
          sheet.getRange(foundRow, colIdx).setValue(val);
        }
      }
      updated++;
    } else {
      const nextRow = sheet.getLastRow() + 1;
      maxId += 1;
      const vals = _resolveFormulas(item.values.slice(), nextRow);
      vals[0] = maxId;
      sheet.getRange(nextRow, 1, 1, vals.length).setValues([vals]);
      existingIndex[key] = nextRow;
      inserted++;
    }
  }

  return { inserted: inserted, updated: updated };
}

function _upsertUserSheet(ss, sheetName, rows) {
  if (!rows.length) {
    return { inserted: 0, updated: 0 };
  }
  const sheet = ss.getSheetByName(sheetName);
  if (!sheet) {
    throw new Error("SHEET_NOT_FOUND:" + sheetName);
  }

  const lastRow = sheet.getLastRow();
  const existingIndex = {};

  if (lastRow >= 2) {
    const keys = sheet.getRange(2, 17, lastRow - 1, 1).getValues(); // Col Q (17) = Clave Única
    for (let i = 0; i < keys.length; i++) {
      const k = _norm(keys[i][0]);
      if (k) {
        existingIndex[k] = i + 2;
      }
    }
  }

  let inserted = 0;
  let updated = 0;

  for (let i = 0; i < rows.length; i++) {
    const item = rows[i];
    const key = _norm(item.dedup_key);
    const foundRow = key ? existingIndex[key] : null;

    if (foundRow) {
      const updates = item.update_on_match || {};
      const colKeys = Object.keys(updates);
      for (let c = 0; c < colKeys.length; c++) {
        const colIdx = Number(colKeys[c]); // 1-based column index
        const val = updates[colKeys[c]];
        if (colIdx >= 1 && colIdx <= 17 && val !== "" && val !== null && val !== undefined) {
          sheet.getRange(foundRow, colIdx).setValue(val);
        }
      }
      updated++;
    } else {
      const nextRow = sheet.getLastRow() + 1;
      const vals = _resolveFormulas(item.values.slice(), nextRow);
      sheet.getRange(nextRow, 1, 1, vals.length).setValues([vals]);
      if (key) {
        existingIndex[key] = nextRow;
      }
      inserted++;
    }
  }

  return { inserted: inserted, updated: updated };
}
