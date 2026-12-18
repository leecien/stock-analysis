import 'dart:convert';

import 'package:material_ui/material_ui.dart';
import 'package:package_info_plus/package_info_plus.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../models.dart';
import '../notifications.dart';
import '../state.dart';

class SettingsPage extends StatefulWidget {
  const SettingsPage({super.key});
  @override
  State<SettingsPage> createState() => _SettingsPageState();
}

class _SettingsPageState extends State<SettingsPage> {
  late AppSettings s;
  late final TextEditingController owner, repo, branch, token, url;
  bool _obscure = true;
  bool _testing = false;
  bool _saving = false;
  String? _testResult;
  String? _saveError;
  bool? _permGranted;
  String _version = '';
  String? _bgLastSuccess;
  String? _bgLastError;
  String? _bgLastErrorAt;

  @override
  void initState() {
    super.initState();
    final cur = AppScope.read(context).settings;
    s = AppSettings(
      source: cur.source,
      ghOwner: cur.ghOwner,
      ghRepo: cur.ghRepo,
      ghBranch: cur.ghBranch,
      ghToken: cur.ghToken,
      customUrl: cur.customUrl,
      notifyEnabled: cur.notifyEnabled,
      notifyLevel: cur.notifyLevel,
      upIsRed: cur.upIsRed,
      ghTokenLoadFailed: cur.ghTokenLoadFailed,
    );
    owner = TextEditingController(text: s.ghOwner);
    repo = TextEditingController(text: s.ghRepo);
    branch = TextEditingController(text: s.ghBranch);
    token = TextEditingController(text: s.ghToken);
    url = TextEditingController(text: s.customUrl);
    _loadMeta();
  }

  Future<void> _loadMeta() async {
    final granted = await notificationPermissionGranted();
    var version = '';
    try {
      final info = await PackageInfo.fromPlatform();
      version = '${info.version}+${info.buildNumber}';
    } catch (_) {
      // 版本資訊讀不到不影響設定頁其他功能
    }
    String? bgSuccess, bgError, bgErrorAt;
    try {
      final prefs = await SharedPreferences.getInstance();
      bgSuccess = prefs.getString('bg_last_success');
      bgError = prefs.getString('bg_last_error');
      bgErrorAt = prefs.getString('bg_last_error_at');
    } catch (_) {
      // 背景檢查狀態讀不到不影響設定頁其他功能
    }
    if (!mounted) return;
    setState(() {
      _permGranted = granted;
      _version = version;
      _bgLastSuccess = bgSuccess;
      _bgLastError = bgError;
      _bgLastErrorAt = bgErrorAt;
    });
  }

  /// ISO 時間轉成本地「yyyy-MM-dd HH:mm」顯示；解析失敗就原樣顯示
  String _fmtBgTime(String? iso) {
    if (iso == null) return '';
    final t = DateTime.tryParse(iso)?.toLocal();
    if (t == null) return iso;
    String two(int n) => n.toString().padLeft(2, '0');
    return '${t.year}-${two(t.month)}-${two(t.day)} ${two(t.hour)}:${two(t.minute)}';
  }

  @override
  void dispose() {
    for (final c in [owner, repo, branch, token, url]) {
      c.dispose();
    }
    super.dispose();
  }

  void _collect() {
    s.ghOwner = owner.text.trim();
    s.ghRepo = repo.text.trim();
    s.ghBranch = branch.text.trim().isEmpty ? 'data' : branch.text.trim();
    s.ghToken = token.text.trim();
    s.customUrl = url.text.trim();
  }

  Future<void> _test() async {
    _collect();
    setState(() {
      _testing = true;
      _testResult = null;
    });
    try {
      final body = await DataService.fetchRemote(s, 'latest');
      final decoded = body.trim().startsWith('{') ? body : '';
      final err = decoded.isEmpty ? '回傳內容不是 JSON' : null;
      if (err != null) throw Exception(err);
      final j = jm(jsonDecode(body));
      final vErr = latestValidationError(j);
      if (vErr != null) throw Exception('連上了，但資料格式不正確：$vErr');
      _testResult = '✅ 連線成功，資料格式正確（${(body.length / 1024).toStringAsFixed(0)} KB）';
    } catch (e) {
      _testResult = '❌ $e';
    }
    if (mounted) setState(() => _testing = false);
  }

  String? _validateInputs() {
    if (s.source == DataSource.github) {
      if (s.ghOwner.isEmpty || s.ghRepo.isEmpty) return 'GitHub 帳號與 Repo 不能空白';
    }
    if (s.source == DataSource.url) {
      final u = Uri.tryParse(s.customUrl);
      final isLocal = u != null && (u.host == 'localhost' || u.host == '127.0.0.1');
      if (u == null || (u.scheme != 'https' && !isLocal)) return '自訂網址必須是 https 開頭';
    }
    return null;
  }

  Future<void> _save() async {
    _collect();
    final invalid = _validateInputs();
    if (invalid != null) {
      setState(() => _saveError = invalid);
      return;
    }
    setState(() {
      _saving = true;
      _saveError = null;
    });
    final st = AppScope.read(context);
    final nav = Navigator.of(context);
    String? warn;
    try {
      await st.updateSettings(s);
    } catch (e) {
      warn = '資料更新失敗：$e';
    }
    // 通知排程獨立處理：網路檢查失敗不能讓排程被跳過
    if (s.notifyEnabled && s.source != DataSource.demo) {
      final granted = await requestNotificationPermission();
      if (!granted) warn = '通知權限尚未授權，請到系統設定開啟通知，否則不會收到警示';
      try {
        await checkNewAlerts(notify: false); // 先記錄目前的警示，之後只通知新的
      } catch (_) {
        warn ??= '目前無法連線檢查警示，背景排程仍會照常執行';
      }
    }
    try {
      await scheduleBackgroundCheck(s);
    } catch (e) {
      warn = '背景檢查排程失敗：$e';
    }
    if (!mounted) return;
    if (warn != null) {
      setState(() {
        _saving = false;
        _saveError = warn;
      });
      return;
    }
    nav.pop();
  }

  @override
  Widget build(BuildContext context) {
    final remote = s.source != DataSource.demo;
    return Scaffold(
      appBar: AppBar(title: const Text('設定'), actions: [
        TextButton(
          onPressed: _saving ? null : _save,
          child: _saving
              ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2))
              : const Text('儲存'),
        ),
      ]),
      body: ListView(padding: const EdgeInsets.all(16), children: [
        const Text('資料來源', style: TextStyle(fontWeight: FontWeight.bold, fontSize: 16)),
        const SizedBox(height: 8),
        SegmentedButton<DataSource>(
          segments: const [
            ButtonSegment(value: DataSource.demo, label: Text('示範資料')),
            ButtonSegment(value: DataSource.github, label: Text('GitHub')),
            ButtonSegment(value: DataSource.url, label: Text('自訂網址')),
          ],
          selected: {s.source},
          onSelectionChanged: (v) => setState(() => s.source = v.first),
        ),
        const SizedBox(height: 12),
        if (s.source == DataSource.demo)
          const Text('使用 App 內建的示範資料，不需要網路。後端架好之後切換到 GitHub。',
              style: TextStyle(color: Colors.grey)),
        if (s.source == DataSource.github) ...[
          const Text('讀取後端每小時更新到 GitHub「data」分支的分析結果。私人 repo 需要 Token（只需要該 repo 的 Contents 讀取權限）。',
              style: TextStyle(color: Colors.grey, fontSize: 13)),
          const SizedBox(height: 12),
          Row(children: [
            Expanded(child: TextField(controller: owner, decoration: const InputDecoration(labelText: '帳號', border: OutlineInputBorder()))),
            const SizedBox(width: 8),
            Expanded(child: TextField(controller: repo, decoration: const InputDecoration(labelText: 'Repo', border: OutlineInputBorder()))),
          ]),
          const SizedBox(height: 10),
          TextField(controller: branch, decoration: const InputDecoration(labelText: '分支', border: OutlineInputBorder())),
          const SizedBox(height: 10),
          TextField(
            controller: token,
            obscureText: _obscure,
            decoration: InputDecoration(
              labelText: 'GitHub Token（私人 repo 才需要）',
              border: const OutlineInputBorder(),
              suffixIcon: IconButton(
                icon: Icon(_obscure ? Icons.visibility : Icons.visibility_off),
                onPressed: () => setState(() => _obscure = !_obscure),
              ),
            ),
          ),
        ],
        if (s.source == DataSource.url) ...[
          const Text('網址底下需要有 latest.json 與 history.json', style: TextStyle(color: Colors.grey, fontSize: 13)),
          const SizedBox(height: 10),
          TextField(
            controller: url,
            keyboardType: TextInputType.url,
            decoration: const InputDecoration(labelText: '網址，例如 https://example.com/data/', border: OutlineInputBorder()),
          ),
        ],
        if (remote) ...[
          const SizedBox(height: 10),
          Row(children: [
            OutlinedButton.icon(
              onPressed: _testing ? null : _test,
              icon: _testing
                  ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2))
                  : const Icon(Icons.wifi_tethering),
              label: const Text('測試連線'),
            ),
            const SizedBox(width: 10),
            if (_testResult != null) Expanded(child: Text(_testResult!, style: const TextStyle(fontSize: 13))),
          ]),
        ],
        const Divider(height: 36),
        const Text('通知', style: TextStyle(fontWeight: FontWeight.bold, fontSize: 16)),
        SwitchListTile(
          contentPadding: EdgeInsets.zero,
          title: const Text('有新警示時通知我'),
          subtitle: const Text('背景約每小時檢查一次（示範資料模式不會通知）'),
          value: s.notifyEnabled,
          onChanged: (v) => setState(() => s.notifyEnabled = v),
        ),
        if (s.notifyEnabled && _permGranted == false)
          Card(
            color: Theme.of(context).colorScheme.errorContainer,
            child: Padding(
              padding: const EdgeInsets.all(12),
              child: Row(children: [
                const Expanded(
                    child: Text('通知權限尚未授權，警示不會出現。請按右邊按鈕授權，或到系統設定 → 應用程式 → 股票AI分析 → 通知 開啟。',
                        style: TextStyle(fontSize: 13))),
                TextButton(
                  onPressed: () async {
                    final granted = await requestNotificationPermission();
                    if (mounted) setState(() => _permGranted = granted);
                  },
                  child: const Text('授權'),
                ),
              ]),
            ),
          ),
        if (s.notifyEnabled)
          Row(children: [
            const Text('通知等級：'),
            const SizedBox(width: 8),
            DropdownButton<String>(
              value: const ['info', 'warning', 'critical'].contains(s.notifyLevel) ? s.notifyLevel : 'warning',
              items: const [
                DropdownMenuItem(value: 'info', child: Text('全部（含關鍵字暴增）')),
                DropdownMenuItem(value: 'warning', child: Text('重要以上')),
                DropdownMenuItem(value: 'critical', child: Text('只有緊急')),
              ],
              onChanged: (v) => setState(() => s.notifyLevel = v ?? 'warning'),
            ),
          ]),
        if (s.notifyEnabled) ...[
          const SizedBox(height: 8),
          Text(
            '背景檢查最後成功：${_bgLastSuccess == null ? '尚無紀錄' : _fmtBgTime(_bgLastSuccess)}',
            style: const TextStyle(fontSize: 13, color: Colors.grey),
          ),
          if (_bgLastError != null)
            Text(
              '背景檢查最後錯誤（${_fmtBgTime(_bgLastErrorAt)}）：$_bgLastError',
              style: TextStyle(fontSize: 13, color: Theme.of(context).colorScheme.error),
            ),
        ],
        const Divider(height: 36),
        const Text('顯示', style: TextStyle(fontWeight: FontWeight.bold, fontSize: 16)),
        SwitchListTile(
          contentPadding: EdgeInsets.zero,
          title: const Text('紅漲綠跌（台灣習慣）'),
          subtitle: const Text('關閉則為綠漲紅跌（美國習慣）'),
          value: s.upIsRed,
          onChanged: (v) => setState(() => s.upIsRed = v),
        ),
        if (_saveError != null) ...[
          const SizedBox(height: 12),
          Text(_saveError!, style: TextStyle(color: Theme.of(context).colorScheme.error, fontSize: 13)),
        ],
        const Divider(height: 36),
        Text('版本 $_version', style: const TextStyle(fontSize: 12, color: Colors.grey)),
        const SizedBox(height: 4),
        const Text('本 App 內容由程式與 AI 自動產生，僅供研究參考，不構成任何投資建議。',
            style: TextStyle(fontSize: 12, color: Colors.grey)),
      ]),
    );
  }
}
