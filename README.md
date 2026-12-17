# gdscript-lsp-bridge

Godotの言語サーバー(TCP)を、標準入出力で話すエディタやClaude Codeから使うための中継です。Pythonの標準ライブラリだけで動きます。

## 使い方

```
python gdscript_lsp_bridge.py
python gdscript_lsp_bridge.py --port 6005
```

- 引数がなければ、今のフォルダから上へ `project.godot` を探し、画面のないGodotを起動してつなぎます。
- `--port 6005` は、開いているエディタにつなぎます。何も起動しません。
- Godotの場所は、`--godot`、環境変数 `GODOT_BIN`、PATHの `godot` の順に探します。

Claude Codeでは、プラグインの `plugin.json` の `lspServers` に書きます。

```json
{
  "gdscript": {
    "command": "python",
    "args": ["path/to/gdscript_lsp_bridge.py"],
    "extensionToLanguage": {".gd": "gdscript"}
  }
}
```

## 注意

- Windowsで、Godot 4.7.2と使っています。ほかのOSでは試していません。
- 画面のないGodotは、プロジェクトに `.godot/` や `.uid` を書くことがあります。
- 同じプロジェクトを2つの窓で使うと、先に起動した側を閉じたときに、もう一方も切れます。

## ライセンス

Apache License 2.0
