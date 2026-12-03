/**
 * ============================================================================
 * ATM PRO LICENSE SERVER — GOOGLE SHEETS + APPS SCRIPT (OPTION A)
 * ============================================================================
 * HƯỚNG DẪN SETUP TRONG 3 PHÚT (TRÊN GMAIL PHỤ):
 * 1. Mở Google Sheets mới -> Menu: Extensions (Tiện ích mở rộng) -> Apps Script.
 * 2. Xóa code mặc định, dán toàn bộ file này vào -> Đổi chuỗi SHARED_SECRET bên dưới
 *    (và cập nhật giống hệt vào LICENSE_SHARED_SECRET trong atm/services/license_service.py).
 * 3. Trên thanh công cụ Apps Script, chọn hàm `setupSheetAndGenerate50Keys` -> bấm Run (Chạy)
 *    -> Cấp quyền truy cập Sheet -> Quay lại tab Google Sheet sẽ thấy tự tạo sẵn 50 Key UNUSED!
 * 4. Bấm nút Deploy (Triển khai) -> New deployment (Tùy chọn triển khai mới):
 *    - Select type: Web app (Ứng dụng web)
 *    - Execute as: Me (Tôi)
 *    - Who has access: Anyone (Bất kỳ ai)  <-- BẮT BUỘC CHỌN ANYONE
 * 5. Copy đường link Web App URL (kết thúc bằng `/exec`) dán vào `APPS_SCRIPT_VERIFY_URL`
 *    trong file `atm/services/license_service.py`. XONG!
 * ============================================================================
 */

var SHARED_SECRET = "ATM_PRO_2026_CHANGE_THIS_SECRET_9F8A7B6C";
var ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";

function computeHmacHex(message, secret) {
  var rawBytes = Utilities.computeHmacSha256Signature(
    message,
    secret,
    Utilities.Charset.UTF_8
  );
  var hex = "";
  for (var i = 0; i < rawBytes.length; i++) {
    var byteVal = rawBytes[i] & 0xff;
    hex += (byteVal < 16 ? "0" : "") + byteVal.toString(16);
  }
  return hex;
}

function computeKeyChecksum(body, secret) {
  var rawBytes = Utilities.computeHmacSha256Signature(
    "KEYCHK:" + body,
    secret,
    Utilities.Charset.UTF_8
  );
  var out = "";
  for (var i = 0; i < 4; i++) {
    var b = rawBytes[i] & 0xff;
    out += ALPHABET.charAt(b % ALPHABET.length);
  }
  return out;
}

function jsonResponse(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function doGet() {
  return jsonResponse({ status: "active", service: "ATM License Registry" });
}

function doPost(e) {
  var lock = LockService.getScriptLock();
  try {
    lock.waitLock(15000);
  } catch (lockErr) {
    return jsonResponse({ status: "error", code: "license.server_error", message: "Server busy, please retry." });
  }

  try {
    if (!e || !e.postData || !e.postData.contents) {
      return jsonResponse({ status: "error", code: "license.invalid_key", message: "Empty request." });
    }

    var body = JSON.parse(e.postData.contents);
    var key = String(body.key || "").trim().toUpperCase();
    var machineId = String(body.machine_id || "").trim().toUpperCase();

    if (!key || !machineId) {
      return jsonResponse({ status: "error", code: "license.invalid_key", message: "Missing key or machine_id." });
    }

    var sheet = SpreadsheetApp.getActiveSpreadsheet().getSheets()[0];
    var values = sheet.getDataRange().getValues();

    // Columns: [0] license_key | [1] status | [2] machine_id | [3] activated_at | [4] note
    for (var rowIdx = 1; rowIdx < values.length; rowIdx++) {
      var rowKey = String(values[rowIdx][0] || "").trim().toUpperCase();
      if (rowKey !== key) continue;

      var rowStatus = String(values[rowIdx][1] || "UNUSED").trim().toUpperCase();
      var boundMachine = String(values[rowIdx][2] || "").trim().toUpperCase();

      // Case 1: Key unused (and no machine bound yet) -> lock to this machine_id permanently
      if (rowStatus === "UNUSED" && !boundMachine) {
        var nowIso = new Date().toISOString();
        sheet.getRange(rowIdx + 1, 2, 1, 3).setValues([["USED", machineId, nowIso]]);
        SpreadsheetApp.flush();

        var sig = computeHmacHex(key + ":" + machineId + ":ACTIVE", SHARED_SECRET);
        return jsonResponse({ status: "success", signature: sig });
      }

      // Case 2: Re-activation on the EXACT same machine (e.g. user reinstalled Windows/App)
      if (rowStatus === "USED" && boundMachine && boundMachine === machineId) {
        var reSig = computeHmacHex(key + ":" + machineId + ":ACTIVE", SHARED_SECRET);
        return jsonResponse({ status: "success", signature: reSig });
      }

      // Case 3: Key already redeemed on another device -> BLOCK
      return jsonResponse({
        status: "error",
        code: "license.key_already_used",
        message: "Key already redeemed on another device."
      });
    }

    return jsonResponse({
      status: "error",
      code: "license.key_not_found",
      message: "License key not found."
    });
  } catch (err) {
    return jsonResponse({
      status: "error",
      code: "license.server_error",
      message: String(err)
    });
  } finally {
    lock.releaseLock();
  }
}

/**
 * Chạy hàm này trực tiếp trên thanh công cụ Apps Script để tự khởi tạo cột
 * và thêm mới 50 Key UNUSED vào cuối bảng Google Sheet!
 */
function setupSheetAndGenerate50Keys() {
  var sheet = SpreadsheetApp.getActiveSpreadsheet().getSheets()[0];
  if (sheet.getLastRow() === 0) {
    sheet.appendRow(["license_key", "status", "machine_id", "activated_at", "note"]);
    sheet.getRange(1, 1, 1, 5).setFontWeight("bold");
  }

  var existing = {};
  var data = sheet.getDataRange().getValues();
  for (var r = 1; r < data.length; r++) {
    existing[String(data[r][0] || "").trim().toUpperCase()] = true;
  }

  var newRows = [];
  while (newRows.length < 50) {
    var groups = [];
    for (var g = 0; g < 3; g++) {
      var part = "";
      for (var c = 0; c < 4; c++) {
        var randIdx = Math.floor(Math.random() * ALPHABET.length);
        part += ALPHABET.charAt(randIdx);
      }
      groups.push(part);
    }
    var body = "ATM-" + groups.join("-");
    var fullKey = body + "-" + computeKeyChecksum(body, SHARED_SECRET);
    if (!existing[fullKey]) {
      existing[fullKey] = true;
      newRows.push([fullKey, "UNUSED", "", "", ""]);
    }
  }

  sheet.getRange(sheet.getLastRow() + 1, 1, newRows.length, 5).setValues(newRows);
  SpreadsheetApp.flush();
}
