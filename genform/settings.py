# -*- coding: utf-8 -*-
"""用户的设置 (快捷键、右键手势轮): 存在用户目录下的一个 JSON 文件里, 和零件文档无关。

位置: %APPDATA%\\GenForm\\settings.json; 环境变量 GENFORM_SETTINGS 可以换一个文件 (自动化测试用, 免得动到用户自己的设置)。
文件坏了或读不了就当没有: 设置丢了只是回到默认, 不能因为它打不开软件。
"""
from __future__ import annotations

import json
import os

from . import actions, command_search


def path():
    custom = os.environ.get('GENFORM_SETTINGS')
    if custom:
        return custom
    base = os.environ.get('APPDATA') or os.path.expanduser('~')
    return os.path.join(base, 'GenForm', 'settings.json')


RECENT = 12
NAVIGATION_PRESETS = ('solidworks', 'fusion')


class Settings:
    def __init__(self, file=None):
        self.file = file or path()
        self.keys = {}          # 动作 id → 快捷键 (只存和默认不一样的; '' = 用户把它清掉了)
        self.gestures = {}      # 'model' / 'sketch' → 8 个动作 id (只存改过的那一套)
        self.language = 'zh'    # 界面语言: zh / en
        self.navigation = NAVIGATION_PRESETS[0]
        self.command_favorites = {}
        self.rules = {}         # 设计规则里改过的 (见 genform/rules.py; 没改的用默认值)
        self.recent = []        # 最近打开 / 保存过的文件 (新的在前, 最多 RECENT 个; 开始页上列出来)
        self.load()

    def load(self):
        try:
            with open(self.file, 'r', encoding='utf-8') as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        if data.get('language') in ('zh', 'en'):
            self.language = data['language']
        if data.get('navigation') in NAVIGATION_PRESETS:
            self.navigation = data['navigation']
        if isinstance(data.get('rules'), dict):
            from . import rules
            self.rules = rules.clean(data['rules'])
        if isinstance(data.get('recent'), list):
            self.recent = [str(item) for item in data['recent'] if isinstance(item, str) and item][:RECENT]
        keys = data.get('shortcuts')
        if isinstance(keys, dict):
            self.keys = {str(name): str(key) for name, key in keys.items() if name in actions.BY_ID}
        wheels = data.get('gestures')
        if isinstance(wheels, dict):
            for which, rows in wheels.items():
                if which in actions.GESTURES and isinstance(rows, list) and len(rows) == 8 \
                        and all(row in actions.BY_ID for row in rows):
                    self.gestures[which] = [str(row) for row in rows]
        favorites = data.get('command_favorites')
        if isinstance(favorites, dict):
            for workspace, entries in favorites.items():
                if workspace in command_search.CUSTOM_WORKSPACES and isinstance(entries, list):
                    cleaned = list(dict.fromkeys(item for item in entries if isinstance(item, str) and item in actions.BY_ID
                                                 and item != 'app.commands'))
                    if cleaned or not entries:
                        self.command_favorites[workspace] = cleaned

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.file), exist_ok=True)
            with open(self.file, 'w', encoding='utf-8') as handle:
                data = {'shortcuts': self.keys, 'gestures': self.gestures}
                if self.language != 'zh':
                    data['language'] = self.language
                if self.navigation != NAVIGATION_PRESETS[0]:
                    data['navigation'] = self.navigation
                if self.command_favorites:
                    data['command_favorites'] = self.command_favorites
                if self.rules:
                    data['rules'] = self.rules
                if self.recent:
                    data['recent'] = self.recent
                json.dump(data, handle, ensure_ascii=False, indent=1)
        except OSError:
            pass

    def remember(self, file):
        """记一个最近用过的文件: 挪到最前面 (同一个文件只留一条, 不分大小写)。"""
        file = os.path.normpath(os.path.abspath(file))
        self.recent = [file] + [item for item in self.recent if os.path.normcase(item) != os.path.normcase(file)]
        del self.recent[RECENT:]
        self.save()

    def forget(self, file):
        self.recent = [item for item in self.recent if os.path.normcase(item) != os.path.normcase(os.path.normpath(file))]
        self.save()

    def set_language(self, code):
        self.language = code
        self.save()

    def set_navigation(self, preset):
        if preset not in NAVIGATION_PRESETS or preset == self.navigation:
            return False
        self.navigation = preset
        self.save()
        return True

    # ---- 快捷键 ----
    def key(self, identifier):
        if identifier in self.keys:
            return self.keys[identifier]
        default = actions.BY_ID[identifier]['default']
        if default and any(key.casefold() == default.casefold() for key in self.keys.values()):
            return ''
        return default

    def set_key(self, identifier, key):
        """给一个动作定快捷键 (key='' = 不要快捷键)。同一个键原来给了别的动作的, 那个动作的清掉。→ 被清掉的动作 id 列表。"""
        taken = [other for other in actions.BY_ID if other != identifier and key and self.key(other).lower() == key.lower()]
        for other in taken:
            self.keys[other] = ''
        if key == actions.BY_ID[identifier]['default']:
            self.keys.pop(identifier, None)
        else:
            self.keys[identifier] = key
        self.save()
        return taken

    def reset_keys(self):
        self.keys = {}
        self.save()

    def favorite_commands(self, workspace):
        return list(self.command_favorites.get(workspace, command_search.QUICK[workspace]))

    def set_favorite_commands(self, workspace, entries):
        if workspace not in command_search.CUSTOM_WORKSPACES or entries == self.favorite_commands(workspace):
            return False
        if tuple(entries) == command_search.QUICK[workspace]:
            self.command_favorites.pop(workspace, None)
        else:
            self.command_favorites[workspace] = list(entries)
        self.save()
        return True

    def reset_favorite_commands(self, workspace):
        if workspace not in self.command_favorites:
            return False
        del self.command_favorites[workspace]
        self.save()
        return True

    # ---- 手势轮 ----
    def wheel(self, which):
        return list(self.gestures.get(which, actions.GESTURES[which]))

    def set_wheel(self, which, index, identifier):
        rows = self.wheel(which)
        rows[index] = identifier
        if rows == actions.GESTURES[which]:
            self.gestures.pop(which, None)
        else:
            self.gestures[which] = rows
        self.save()

    def reset_wheels(self):
        self.gestures = {}
        self.save()
