# 更新履歴 / Changelog

## Ver.2.3.7（2026.12）

### 不具合修正・入力検証の改善

- SPシートで同じ室使用条件やスケジュールなどを重複して定義した場合、入力エラーとして重複箇所を表示するようにしました。
- 英語版において、ホテル等・病院等の廊下、ロビー、共用部の便所、喫煙室と、ホテル等のフロント、事務室について、日中・終日のいずれを選んでも入力エラーになる不具合を修正しました。

### Bug fixes and input validation improvements

- Builelib now reports duplicate definitions in SP sheets as input errors and shows both locations. This includes duplicate room usage conditions and schedules.
- Fixed a validation error in the English version that occurred when selecting either the daytime or 24-hour option. This affected corridors, lobbies, common restrooms, and smoking rooms in hotels and hospitals, as well as front desks and offices in hotels.

## Ver.2.3.6（2026.12）

### 機能追加・変更

- WEBPRO Ver.3.11の機械換気設備入力シートに対応しました。様式3-1の「基準設定仕様の設定」と様式3-3の追加列を読み込めます。従来の様式も引き続き利用できます。

### 不具合修正・入力検証の改善

- 英語版で、学校等の室用途 `Dormitory room` が読み込めない問題を修正しました。
- 空調・換気・照明・給湯・昇降機の設備別BEIが、二重の切り上げで0.01大きくなる場合がある不具合を修正しました。

### New features and changes

- Added support for WEBPRO Ver.3.11 mechanical ventilation input sheets, including the reference specification setting in Form 3-1 and the additional column in Form 3-3. Earlier sheet formats remain supported.

### Bug fixes and input validation improvements

- Fixed an issue that prevented Builelib from reading the English room type `Dormitory room` for school buildings.
- Fixed an issue where rounding up twice could increase the reported BEI by 0.01 for air conditioning, ventilation, lighting, hot water supply, and elevators.

## Ver.2.3.5（2026.11）

### 機能追加・変更

- 複数室が属する空調ゾーンの入力・計算に対応しました。
- SP-AC-OA（外気補正）シートから、空調機群ごとの日別外気エンタルピー補正値を読み込み、外気負荷計算に反映できるようにしました。外気冷房効果の計算には補正前の外気エンタルピーを使用します。
- SP-AC-RL（室負荷）の日別室負荷は、室負荷の種類を「冷房」「暖房」として指定する方式に変更しました。

### 不具合修正・入力検証の改善

- 様式2-2（外壁構成）と様式2-4（外皮）のシート名は、末尾の空白の有無にかかわらず読み込めるようにしました。
- 対応様式のシート名とA1セルの様式番号の不整合、および同じ様式のシートの重複を入力エラーとして検出するようにしました。
- 室と空調ゾーンの対応、所属室の用途・面積、空調機群名称、外皮の参照先の検証を追加しました。
- 様式2-7（空調機）の「設計最大外気風量」が空欄の場合も計算できるように修正しました。

### New features and changes

- Added input and calculation support for air-conditioning zones containing multiple rooms.
- Added support for daily outdoor-air enthalpy corrections per air-handling unit group through the SP-AC-OA sheet. Corrections apply to outdoor-air load calculations; outdoor-air cooling effects use the uncorrected enthalpy.
- Changed SP-AC-RL daily room load types to `冷房` (cooling) and `暖房` (heating).

### Bug fixes and input validation improvements

- Accepted sheet names for Form 2-2 (wall construction) and Form 2-4 (envelope) with or without trailing spaces.
- Added input errors for mismatches between supported sheet names and form identifiers in cell A1, and for duplicate sheets representing the same form.
- Added validation of room-to-zone membership, member room usage and area, air-handling unit group names, and envelope zone references.
- Fixed calculations when the design maximum outdoor-air volume in Form 2-7 is blank.

## Ver.2.3.4（2026.10）

### 機能追加

- 基準設定仕様の入力を可能としました。

### New feature

- Added support for entering reference specification settings.

## Ver.2.3.3（2026.10）

### 不具合修正

- 窓のガラスの層数に「三層以上の複層」を指定すると、入力検証でエラーになる不具合を修正しました。
- 空調運転モード入力シートで「冷房期」「中間期」「暖房期」と入力した場合も、それぞれ「冷房」「中間」「暖房」として扱えるように修正しました。

### Bug fixes

- Fixed an input validation error when selecting three or more glazing layers (`三層以上の複層`).
- Fixed parsing of the air-conditioning operation mode sheet so that `冷房期`, `中間期`, and `暖房期` are accepted as `冷房`, `中間`, and `暖房`, respectively.

過去のリリース / Previous releases: [GitHub Releases](https://github.com/MasatoMiyata/builelib/releases)
