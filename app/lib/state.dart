import 'dart:convert';

import 'package:flutter/services.dart' show rootBundle;
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:http/http.dart' as http;
import 'package:material_ui/material_ui.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'models.dart';

/// 資料來源：示範資料（內建）、GitHub（data 分支）、自訂網址
enum DataSource { demo, github, url }

class AppSettings {
  DataSource source;
  String ghOwner, ghRepo, ghBranch, ghToken, customUrl, notifyLevel;
  bool notifyEnabled, upIsRed;

  /// 曾設定過 Token，但這次讀不到（安全儲存讀取失敗或遺失）。
  /// 為 true 時不可退成匿名請求，否則私人 repo 會 404 且背景通知默默停掉。
  bool ghTokenLoadFailed;

  AppSettings({
    this.source = DataSource.demo,
    this.ghOwner = 'leecien',
    this.ghRepo = 'stock-analysis',
    this.ghBranch = 'data',
    this.ghToken = '',
    this.customUrl = '',
    this.notifyEnabled = true,
    this.notifyLevel = 'warning',
    this.upIsRed = true,
    this.ghTokenLoadFailed = false,
  });

  static const _secure = FlutterSecureStorage();

  /// 讀取 Token：依序嘗試安全儲存、舊版 SharedPreferences 遷移。
  /// `ghTokenConfigured` 記錄「使用者曾設定過 Token」：讀到非空 Token 時補寫 true
  /// （遷移舊使用者）；曾設定過卻讀不到（安全儲存失敗或遺失）時 loadFailed=true，
  /// 讓上層報錯而不是默默退成匿名請求。從未設定過（公開 repo）則 loadFailed=false。
  static Future<({String token, bool loadFailed})> _loadToken(SharedPreferences p) async {
    final configured = p.getBool('ghTokenConfigured') ?? false;
    try {
      final stored = await _secure.read(key: 'ghToken');
      if (stored != null && stored.isNotEmpty) {
        if (!configured) await p.setBool('ghTokenConfigured', true);
        return (token: stored, loadFailed: false);
      }
    } catch (_) {
      // 安全儲存不可用時退回舊位置（背景 isolate 偶爾會失敗）
    }
    final legacy = p.getString('ghToken') ?? '';
    if (legacy.isNotEmpty) {
      try {
        await _secure.write(key: 'ghToken', value: legacy);
        await p.remove('ghToken');
      } catch (_) {}
      await p.setBool('ghTokenConfigured', true);
      return (token: legacy, loadFailed: false);
    }
    return (token: '', loadFailed: configured);
  }

  static Future<AppSettings> load() async {
    final p = await SharedPreferences.getInstance();
    final token = await _loadToken(p);
    return AppSettings(
      source: DataSource.values.firstWhere((e) => e.name == p.getString('source'),
          orElse: () => DataSource.demo),
      ghOwner: p.getString('ghOwner') ?? 'leecien',
      ghRepo: p.getString('ghRepo') ?? 'stock-analysis',
      ghBranch: p.getString('ghBranch') ?? 'data',
      ghToken: token.token,
      ghTokenLoadFailed: token.loadFailed,
      customUrl: p.getString('customUrl') ?? '',
      notifyEnabled: p.getBool('notifyEnabled') ?? true,
      notifyLevel: p.getString('notifyLevel') ?? 'warning',
      upIsRed: p.getBool('upIsRed') ?? true,
    );
  }

  Future<void> save() async {
    final p = await SharedPreferences.getInstance();
    await p.setString('source', source.name);
    await p.setString('ghOwner', ghOwner.trim());
    await p.setString('ghRepo', ghRepo.trim());
    await p.setString('ghBranch', ghBranch.trim());
    try {
      if (ghToken.trim().isEmpty) {
        await _secure.delete(key: 'ghToken');
      } else {
        await _secure.write(key: 'ghToken', value: ghToken.trim());
      }
      await p.remove('ghToken');
    } catch (_) {
      await p.setString('ghToken', ghToken.trim());
    }
    await p.setBool('ghTokenConfigured', ghToken.trim().isNotEmpty);
    ghTokenLoadFailed = false; // 已依目前輸入重新儲存，記憶體狀態與持久狀態一致
    await p.setString('customUrl', customUrl.trim());
    await p.setBool('notifyEnabled', notifyEnabled);
    await p.setString('notifyLevel', notifyLevel);
    await p.setBool('upIsRed', upIsRed);
  }
}

class FetchResult {
  final String body;
  final bool fromCache;
  final String? warning;
  FetchResult(this.body, {this.fromCache = false, this.warning});
}

/// 讀取 latest.json / history.json
class DataService {
  /// 快取 key 含來源識別，切換 repo/分支/網址不會拿舊來源的資料充數
  static String cacheKey(AppSettings s, String name) {
    final identity = s.source == DataSource.github
        ? 'gh:${s.ghOwner}/${s.ghRepo}@${s.ghBranch}'
        : 'url:${s.customUrl.trim()}';
    return 'cache_${s.source.name}_${stableHash(identity)}_$name';
  }

  static void _validate(String name, String body) {
    final decoded = jsonDecode(body);
    if (decoded is! Map) throw const FormatException('資料格式不正確（不是 JSON 物件）');
    final j = jm(decoded);
    final err = name == 'history' ? historyValidationError(j) : latestValidationError(j);
    if (err != null) throw FormatException(err);
  }

  static Future<String> fetchRemote(AppSettings s, String name) async {
    late Uri uri;
    final headers = <String, String>{};
    if (s.source == DataSource.github) {
      if (s.ghToken.isEmpty) {
        if (s.ghTokenLoadFailed) {
          // 曾設定 Token 卻讀不到：不可退成匿名請求，否則私人 repo 404 且背景通知默默停掉。
          // 拋錯讓前台顯示警告、背景檢查由 WorkManager 重試。
          throw Exception('無法讀取已儲存的 GitHub Token（安全儲存讀取失敗），請開啟 App 重新儲存設定');
        }
        // 公開 repo 走 raw CDN：免 Token，也避開 api.github.com 未授權 60 次/小時的限制
        uri = Uri.https('raw.githubusercontent.com',
            '/${s.ghOwner}/${s.ghRepo}/${s.ghBranch}/public/$name.json');
      } else {
        uri = Uri.https('api.github.com', '/repos/${s.ghOwner}/${s.ghRepo}/contents/public/$name.json',
            {'ref': s.ghBranch});
        headers['Accept'] = 'application/vnd.github.raw+json';
        headers['X-GitHub-Api-Version'] = '2022-11-28';
        headers['Authorization'] = 'Bearer ${s.ghToken}';
      }
    } else {
      var base = s.customUrl.trim();
      final parsed = Uri.tryParse(base);
      final isLocal = parsed != null && (parsed.host == 'localhost' || parsed.host == '127.0.0.1');
      if (parsed == null || (parsed.scheme != 'https' && !isLocal)) {
        throw Exception('自訂網址必須是 https（Android 會封鎖明文 http）');
      }
      if (!base.endsWith('/')) base = '$base/';
      uri = Uri.parse('$base$name.json');
    }
    final r = await http.get(uri, headers: headers).timeout(const Duration(seconds: 30));
    if (r.statusCode == 401) {
      throw Exception('GitHub Token 無效或已到期（401），請重新產生 Token');
    }
    if (r.statusCode == 403) {
      if (r.headers['x-ratelimit-remaining'] == '0') {
        throw Exception('GitHub 請求次數已達上限，請稍後再試（或在設定填入 Token 提高上限）');
      }
      throw Exception('沒有權限讀取（403），請確認 repo 權限與 Token 設定');
    }
    if (r.statusCode == 404) {
      throw Exception('找不到資料（404）：請確認 repo、分支名稱，以及後端是否已經執行過');
    }
    if (r.statusCode != 200) throw Exception('下載失敗：HTTP ${r.statusCode}');
    return utf8.decode(r.bodyBytes);
  }

  static Future<FetchResult> load(AppSettings s, String name,
      {Future<String> Function()? fetchOverride}) async {
    if (s.source == DataSource.demo) {
      return FetchResult(await rootBundle.loadString('assets/demo/$name.json'));
    }
    final prefs = await SharedPreferences.getInstance();
    final key = cacheKey(s, name);
    try {
      final body = fetchOverride != null ? await fetchOverride() : await fetchRemote(s, name);
      _validate(name, body); // 結構驗證通過才存快取，壞資料不會毒化離線退路
      await prefs.setString(key, body);
      return FetchResult(body);
    } catch (e) {
      final cached = prefs.getString(key);
      if (cached != null) {
        try {
          _validate(name, cached);
          return FetchResult(cached, fromCache: true, warning: '無法更新，顯示上次的資料（$e）');
        } catch (_) {
          await prefs.remove(key); // 快取本身已損壞，清掉避免一直顯示壞資料
        }
      }
      rethrow;
    }
  }
}

/// 全 App 共用狀態
class AppState extends ChangeNotifier {
  AppSettings settings = AppSettings();
  Latest? latest;
  HistoryData? history;
  bool loading = true;
  DateTime? lastFetchedAt;
  Set<String> readAlertIds = {};
  bool historyLoading = false;
  String? error;
  String? warning;
  String? historyError;

  Future<void> init() async {
    settings = await AppSettings.load();
    final p = await SharedPreferences.getInstance();
    readAlertIds = (p.getStringList('read_alert_ids') ?? []).toSet();
    await refresh();
  }

  int get unreadAlertCount =>
      (latest?.alerts ?? []).where((a) => a.level != 'info' && !readAlertIds.contains(a.id)).length;

  Future<void> markAlertsRead() async {
    final ids = (latest?.alerts ?? []).map((a) => a.id).toSet();
    if (ids.isEmpty || ids.every(readAlertIds.contains)) return;
    readAlertIds = ids;
    final p = await SharedPreferences.getInstance();
    await p.setStringList('read_alert_ids', ids.toList());
    notifyListeners();
  }

  /// 回到前景時：資料超過 [maxAge] 才重新抓，避免每次切換都打網路
  Future<void> refreshIfStale({Duration maxAge = const Duration(minutes: 30)}) async {
    if (loading) return;
    final last = lastFetchedAt;
    if (last != null && DateTime.now().difference(last) < maxAge) return;
    await refresh();
  }

  Future<void> refresh() async {
    loading = true;
    error = null;
    notifyListeners();
    try {
      final r = await DataService.load(settings, 'latest');
      latest = Latest.fromJson(jm(jsonDecode(r.body)));
      lastFetchedAt = DateTime.now();
      warning = r.warning;
    } catch (e) {
      error = '$e';
    }
    loading = false;
    notifyListeners();
  }

  Future<void> loadHistory({bool force = false}) async {
    if (historyLoading || (history != null && !force)) return;
    historyLoading = true;
    historyError = null;
    notifyListeners();
    try {
      final r = await DataService.load(settings, 'history');
      history = HistoryData.fromJson(jm(jsonDecode(r.body)));
    } catch (e) {
      historyError = '$e';
    }
    historyLoading = false;
    notifyListeners();
  }

  Future<void> updateSettings(AppSettings s) async {
    settings = s;
    await s.save();
    history = null;
    await refresh();
  }
}

class AppScope extends InheritedNotifier<AppState> {
  const AppScope({super.key, required AppState state, required super.child}) : super(notifier: state);

  static AppState of(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<AppScope>()!.notifier!;

  /// 不訂閱變化（可在 initState 使用）
  static AppState read(BuildContext context) =>
      context.getInheritedWidgetOfExactType<AppScope>()!.notifier!;
}
