"""Use Windows' installed OCR language packs for visible image-only slides."""
import json
import os
from pathlib import Path
import subprocess


# Read file names as data over stdin. No script or page content is interpolated.
_OCR = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1'
} | Select-Object -First 1
function Wait-Operation($operation, $type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($operation))
    return $task.GetAwaiter().GetResult()
}
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (!$engine) {exit 1}
$files = [Console]::In.ReadToEnd() | ConvertFrom-Json
foreach ($file in $files) {
    $stream = $null
    $bitmap = $null
    $body = ''
    try {
        $item = Wait-Operation ([Windows.Storage.StorageFile]::GetFileFromPathAsync($file)) ([Windows.Storage.StorageFile])
        $stream = Wait-Operation ($item.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
        $decoder = Wait-Operation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Wait-Operation ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result = Wait-Operation ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $body = $result.Text
    } catch { $body = '' }
    finally {
        if ($bitmap) { $bitmap.Dispose() }
        if ($stream) { $stream.Dispose() }
    }
    [Console]::WriteLine((ConvertTo-Json -InputObject $body -Compress))
}
"""


def recognize(paths):
    """Run a single bounded, on-demand batch. Missing OS support is non-fatal."""
    if os.name != 'nt' or not paths:
        return []
    exe = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    try:
        result = subprocess.run(
            [str(exe), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', _OCR],
            input=json.dumps([str(p) for p in paths]).encode('ascii'),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=45,
            creationflags=subprocess.CREATE_NO_WINDOW, check=True,
        )
        texts = [json.loads(line) for line in result.stdout.decode('utf-8-sig').splitlines()]
        if len(texts) == len(paths) and all(isinstance(text, str) for text in texts):
            return [text.strip()[:2000] for text in texts]
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return []
