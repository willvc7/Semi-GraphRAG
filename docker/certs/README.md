# 額外信任的根憑證（選用）

若你的網路會攔截並重簽 HTTPS（例如企業的 Zscaler、防毒軟體的 TLS 檢查），容器內預設不信任該根憑證：
建置時 `uv sync` 下載套件會出現 `invalid peer certificate: UnknownIssuer`，執行時呼叫 Gemini API 也會失敗。

把該根憑證以 **PEM 格式、副檔名 `.crt`** 放在此資料夾，Docker 建置時會加入容器的系統信任清單，
建置（uv）與執行（Gemini、httpx）都會使用。

- 此資料夾中除了本說明以外的檔案都已列入 `.gitignore`，不會被提交。
- 沒有放任何憑證時，映像檔行為與一般建置相同。

Windows 匯出範例（PowerShell，以 Zscaler 為例）：

```powershell
$c = Get-ChildItem Cert:\LocalMachine\Root | Where-Object Subject -like '*Zscaler Root CA*' | Select-Object -First 1
$pem = "-----BEGIN CERTIFICATE-----`n" + [Convert]::ToBase64String($c.RawData, 'InsertLineBreaks') + "`n-----END CERTIFICATE-----`n"
Set-Content -Path docker\certs\corporate-root.crt -Value $pem -Encoding ascii
```
