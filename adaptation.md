# Адаптация `dev` относительно вендорского апстрима

`dev` — это вендорский апстрим `b02dde9` (`comol/ai_rules_1c`, ветка `main`) плюс дельта, описанная
ниже. Файл — **реестр текущей дельты**, а не хронология: что отличается от апстрима, зачем и что с этим
делать при следующей синхронизации. Этапы, даты и числа проверок здесь не ведутся — они в
`content/skills/1c-metadata-manage/docs/CHANGELOG.md`. Отличие без записи считается ошибкой
синхронизации и приводится к апстриму.

## Принципы синхронизации

1. **Апстрим — канон для своих файлов.** Расхождение в файле апстрима берётся в пользу апстрима, если
   отличие не записано здесь.
2. **Синхронизация — merge `upstream/main` в `dev` двумя коммитами.** «`main` / `master` обновлён»
   означает `upstream/main`.
   1. **Коммит 1 — merge апстрима как есть.** После merge ветка `main` — чистый апстрим.
      Конфликты разрешаются минимально: сохраняются только уже зарегистрированные в этом файле
      адаптации (разделы A–F), новых доработок портов в merge не включается.
   2. **Коммит 2 — наши адаптации.** Отдельным коммитом поверх merge: правки Python-пар (включая
      перенос дельты в `.py`), тесты, документы и обновление этого реестра. Итог: `dev` — апстрим
      плюс наши адаптации, `main` — без них.
3. **Наши добавления в файлы апстрима — отдельными абзацами**, а не правкой его предложений: правка
   внутри предложения даёт конфликт при каждой правке этого предложения у апстрима. Немногие
   сознательные исключения перечислены в разделе E.
4. **Ревизия пар после каждой синхронизации.** Для каждого `.ps1`/`.py`, изменённого апстримом или
   нами, вторая половина пары сверяется по содержимому: гейты `-DryRun`/`-Force`, защита поддержки,
   чтение `.dev.env`, способ записи XML, путь к валидатору. Версия в шапке паритет не доказывает.
5. **Вендорские `.ps1` — как в `b02dde9`, кроме одного исключения.** Единственная изменённая пара —
   `1c-meta-validate` (`meta-validate.ps1` и `meta-validate.py`): полная inline-регистрация
   Managed-формы принимается, потому что канонический `cfe-transfer` пишет регистрацию в форме
   источника. Правится валидатор, а не канонический писатель. Подробности — раздел B.
6. **Вендорский Python — тоже канон.** Наши добавления — `.py` в
   `content/skills/1c-metadata-manage/tools/` (список вендорских файлов и правки в них — раздел B) и
   `.py`-инструменты наших собственных навыков (раздел A). Правки вендорских тестов — только те, что
   записаны здесь: `tools/tests/python-ports-regression.py` (проверки портов и ослабленное правило
   «у документированных команд есть `.py`»), `tools/tests/web-python-regression.py` (публикация
   HTTP-сервисов расширений), `tools/tests/metadata-tools-regression.ps1` (случаи inline-регистрации
   формы из раздела B).
7. **Наши исправления живут в Python-портах** и помечены в коде `# Local:` или заголовком
   `Deviation`, перечислены здесь и в `content/skills/1c-metadata-manage/NOTICE.md`.
8. **Ошибки апстрима, исправленные у нас, — кандидаты в support.** Когда апстрим исправит ошибку,
   наше отличие удаляется. Совпадение с апстримом отклонением не считается и здесь не описывается.
9. **Инструменты сверх апстрима оставляются только по явному решению** и перечислены в разделе C.
   Если у апстрима появился аналог, наш вариант приводится к нему.
10. **MCP-серверы: канон — документация апстрима** `content/skills/mcp-1c-tools/docs/`. В наших
    навыках — только маршруты использования (какой инструмент отвечает на какой вопрос и что не
    годится); настройка сервера, имена аргументов и флаги развёртывания — у апстрима.
11. **Навыки описывают только целевое поведение**: без истории проверок, дат сборок и условий
    совместимости. Провенанс инструмента — в его `docs/`.
12. **Правки навыков из рабочих проектов.** Рабочий проект несёт установленную, как правило более
    старую, версию навыков; правки сверяются с версией установки. Сначала перенос как есть отдельным
    коммитом, затем редактура по этим принципам.
13. **`AGENTS.md` не дополняется маршрутами наших навыков** — хост находит навыки по `description` в
    `SKILL.md`. После синхронизации бюджеты `tools/validate-rules.ps1` проверяются вручную: CI для
    `dev` их не проверяет. Это размер `AGENTS.md`, отдельного правила, набора полного цикла и
    стартового набора субагента (`AGENTS.md` + `subagent-core.md` + промпт агента), длина описаний
    навыков, агентов и правил; пределы — в параметрах валидатора.
    Исключение: в набор полного цикла (`-HotPathMaxBytes`) входит наш абзац «Without `1c-data-mcp`» в
    Gate 3a (`content/rules/verification-gates.md`). Почему: в рабочих проектах нет `1c-data-mcp`, и
    без абзаца Gate 3a не выполняется никогда. Если апстрим опустит лимит ниже, допустимое
    превышение — ровно этот абзац, всё сверх — ошибка.
14. **История `dev` переписывается только диапазоном `dev ^upstream/main ^origin/dev`.** Иначе
    меняются хэши коммитов апстрима, включая подписанные merge-коммиты, и следующая синхронизация
    приносит дубли.
15. **Документы перед коммитом проверяются навыком `audit-review`.**

## Чек-лист после синхронизации

- [ ] Синхронизация оформлена двумя коммитами (принцип 2): сначала merge апстрима как есть без
      новых доработок портов, затем отдельный коммит с нашими адаптациями (Python-пары, тесты,
      документы, этот реестр).
- [ ] `git diff --name-status upstream/main dev` — каждый путь покрыт этим файлом.
- [ ] Ревизия пар по изменённым `.ps1`/`.py` (принцип 4).
- [ ] `python3 -B tools/tests/python-ports-regression.py --python-only`,
      `python3 -B tools/tests/web-python-regression.py`,
      `python3 -B tools/tests/extension-tools-regression.py` — без падений.
- [ ] Бюджеты валидатора (принцип 13) не превышены, кроме исключения принципа 13.
- [ ] Новые файлы апстрима в `tools/` не перетёрли наши правки из разделов B и C.

## Протокол установки (`AGENT-INSTALL.md`)

Правила ставятся по протоколу `AGENT-INSTALL.md`. Без `pwsh` его выполняет агент с пониманием
контекста: решения по каждому сомнительному файлу принимаются по содержимому, а не по флагу. Механику
— копирование, преобразование frontmatter, пути, хэши, манифест — выполняет одноразовый код в
scratchpad; в репозиторий он не кладётся (третий установщик рядом с `install.ps1` и протоколом).

1. **Сначала `dev`.** Синхронизация с апстримом и аудит завершены. Правки навыков, сделанные в
   проекте, перенесены в `dev` до обновления (принцип 12) — иначе обновление их заморозит или затрёт.
2. **План, без записи на диск.** По каждому проекту: что добавится, обновится, удалится, останется
   нетронутым и что сомнительно — с причиной. Сомнительное решает пользователь.
3. **Применение — только после согласия с планом.** Перед ним архив `.claude/`, `.codex/`,
   `AGENTS.md`, `CLAUDE.md`, `.ai-rules.json` и затронутых файлов вне проекта (`~/.codex/prompts/`).
   Код выполняет утверждённый план и ничего не решает сам.
4. **Проверка.** Каждый файл — против источника с ожидаемым преобразованием, манифест — против диска,
   ссылки в установленных копиях, отсутствие `__pycache__`, проектные файлы не тронуты. Расхождения —
   в отчёт до работы в проекте.

Как поступать с файлами:

- **Управляемый файл изменён на месте** (хэш ≠ `installedHash`): выяснить, что в правке. Перенесена в
  `dev` — взять из `dev`; не перенесена — сначала перенос. Молча помечать `userModified` нельзя.
- **Проектные файлы с `userModified`** (`.mcp.json`, `.codex/config.toml`, `openspec/project.md`,
  `USER-RULES.md`, `memory.md`, `LLM-RULES.md`, `CLAUDE.md`): не перезаписывать и не генерировать
  заново.
- **`.dev.env`**: только дописать недостающие ключи, значения не менять. `INFOBASE_ROLE` задаёт
  пользователь.
- **Файлы OpenSpec** (`opsx/*`, `openspec-*`): обновляются из текущего бандла; неучтённая копия,
  совпадающая с файлом бандла байт в байт, берётся под управление, как это делает `install.ps1`.
- **`__pycache__`**: не копировать; копию, оставшуюся от прошлой установки, удалить.
- **Общие файлы вне проекта** (`~/.codex/prompts/*.md`) принадлежат манифестам нескольких проектов.
- **Сироты манифеста** (источника в `dev` больше нет) удаляются. Файлы вне манифеста не трогаются без
  решения пользователя.

## A. Собственные навыки и агенты

- `content/skills/1c-extension-analysis/` — анализ расширения конфигурации: зачем оно изменяет типовую,
  реестр изменений, отчёт заказчика; инструменты — только Python.
- `content/skills/1c-ui-testing/` — UI-тестирование через тестовый клиент и менеджер тестирования
  платформы. **Почему своё:** пути апстрима (QA MCP, web client) не знают сохранённых сценариев
  TestClient, а QA MCP в рабочих проектах не используется (обвязка рассчитана на Windows, наш менеджер —
  толстый клиент). **Что при синхронизации:** интерактивные проверки — путями апстрима; тексты про
  TestClient — раздел «Saved thin / thick client scenarios» в `content/rules/ui-testing-tools.md` (читают
  `1c-tester`, шаг 4 `/deploy-and-test`, `/test-fix-loop`) и строка «QA MCP Testing» в
  `content/agents/tester.md`; разделы переносятся при конфликте. Не кандидат в support.
- `content/skills/1c-test-debug/` — проверки на тестовой базе без человека у экрана (код и журнал
  регистрации через отладочное расширение, HTTP-вызовы с `.dev.env`, `/CheckModules`); раннер
  `1c-ui-testing` вызывает его `ib-errors.py`. **Почему своё:** в рабочих проектах нет `1c-data-mcp`.
  **Что при синхронизации:** Gate 3a через `Dbg_Executor` — абзац «Without `1c-data-mcp`» в
  `content/rules/verification-gates.md` и фраза в `content/rules/sdd-propose.md` (вслед за
  абзацем-хозяином); вид `unit` как раннер проекта — абзац в `content/skills/1c-business-tests/SKILL.md`.
  Абзац в Gate 3a укорачивать, а не расширять.
- `content/skills/1c-ibsrv-ops/` — автономный сервер 1С (`ibsrv`) как публикация тестовой базы
  (`1c-test-debug`, `1c-ui-testing`); ключ `IBSRV_DIR` — блоком в `.dev.env.example` после
  `INFOBASE_PUBLISH_URL` (установщик создаёт `.dev.env` из примера). Раздел «Lifecycle and the
  shell that starts it» — про приватный PID namespace sandbox-вызова DSH (bwrap `--unshare-pid`
  `--die-with-parent`): сервер не переживает вызов, который его запустил, а управляемый job
  держит namespace живым, пока живёт его процесс; вне sandbox действует обычное поведение
  `setsid`/`--daemon`. Формулировка намеренно условная — это свойство песочницы, а не Unix.
- `content/skills/1c-change-accept/` — приёмка изменения поведения: сценарный план при требованиях
  (`docs/test-plan.md` — единый формат и для OpenSpec-изменений, и для обычных), прогон на
  поставляемой ревизии, статусы `PASS`/`FAIL`/`BLOCKED-UNVERIFIED`/`WAIVED`, переиспользование
  `verify.md` вместо второго журнала. **Почему своё:** маршрут по умолчанию — собственный сценарий
  TestClient (`1c-ui-testing`) и серверные проверки (`1c-test-debug`), а QA MCP/браузер — только по
  явной причине проекта; приёмка не заменяет ревью и не запускает ревьюера. **Что при синхронизации:**
  абзацы в `content/rules/{sdd-propose,sdd-apply,sdd-integrations,verification-delivery,ui-testing-tools,dev-standards-env}.md`,
  `openspec/changes/README.md`, `openspec-agents` и `content/agents/{tester,openspec-tester,openspec-implementer}.md`
  держатся ссылкой на навык, а не копией формата; закреплено `tools/tests/sdlc-acceptance-regression.py`.
- `content/skills/openspec-agents/` — работа над изменением OpenSpec с агентами и неинтерактивный запуск
  агента; `content/skills/audit-review/` — проверка содержимого перед коммитом.
- `content/agents/extension-analyst.md`, `content/agents/openspec-tester.md`,
  `content/agents/openspec-implementer.md` — наши субагенты; зарегистрированы правками внутри
  предложений апстрима: счётчик и каталог агентов, `allowParallel`, тир `coding`
  (`content/rules/subagents.md`), read-only список (`content/rules/subagent-core.md`), владение
  артефактами — абзацем после таблицы в `content/rules/sdd-integrations.md`.

## B. Python-рантайм `1c-metadata-manage`

**Политика.** Эталонный рантайм — PowerShell (`*.ps1`); наша дельта — `.py`-двойник рядом с тем же
именем и ключами в стиле PowerShell (`-ObjectPath`, `-Force`, `-NoValidate`), чтобы документированная
строка переносилась заменой `powershell.exe -File …ps1` на `python3 …py` (значение с ведущего `-` — как
`-Flag=value`). Паттерны: точки входа — `<tool>/scripts/*.py`, приватные хелперы — `_*.py` там же,
общие помощники — `_shared/*.py`, всё это в `content/skills/1c-metadata-manage/tools/`; проверки — в
`tools/tests/` (корень репозитория). Числа входов и хелперов — из
`tools/tests/python-ports-regression.py`, не из этой прозы.

**Вендорские `.py` — не наши** (пути относительно `content/skills/1c-metadata-manage/tools/`; правятся
только по записи ниже): `1c-form-compile/scripts/form-compile.py`,
`1c-form-scaffold/scripts/{form-add,remove-form}.py`, `1c-meta-edit/scripts/meta-edit.py`,
`1c-meta-validate/scripts/meta-validate.py`,
`1c-web-ops/scripts/{web-info,web-publish,web-stop,web-unpublish,web_common}.py`, `_common/dev_env.py`.

**Наши правки в вендорских `.py`:**

- `form-add.py` — перенос ключа `-RegisterExisting` (он уже есть в вендорском `form-add.ps1`): паритет,
  не отклонение; встроенный guard сам читает `.dev.env` и хранит фолбэк `.v8-project.json` — логика
  апстрима.
- `remove-form.py` — `support_guard.assert_edit_allowed(owner, 'editable')` перед первой мутацией:
  заблокированный объект отвергается и с `-Force`, `-DryRun` read-only; у вендорского `.ps1` гейта нет.
- `meta-edit.py` — EPF/ERF проверяются Python-рантаймом `1c-epf-validate/scripts/epf-validate.py` без
  `pwsh` (вендорский `.py` запускал `.ps1` через хост); `.ps1` не меняется.
- `web_common.py` — маскирование учётных данных в логе Apache (`info`) и фолбэк корня на `.v8-project.json`.

**Веб-команды `1c-web-ops`:** четыре CLI-входа (`web-info`, `web-publish`, `web-stop`, `web-unpublish`)
совпадают с `b02dde9` байт в байт; локально адаптирован только `web_common.py` (см. выше); тест —
`tools/tests/web-python-regression.py` (фикстуры и подменённые процессы, не живой Apache/1C).

**Отличия портов от поведения апстрима** (только реальные расхождения):

| Порт | Отличие | Почему / что при синхронизации |
|---|---|---|
| `form-edit.py` | Локально: `removeElements` / `removeCommands` — совместимое написание канонических `remove` (та же проверка плана, при отказе ничего не пишется); запись двух файлов (`Form.xml` и `Form/Module.bsl`) одной ограниченной транзакцией: staging, при сбое второго файла первый восстанавливается, при неудачном откате остаётся `<файл>.recover`. **Best-effort, не crash-atomic** | Канонический `.ps1` пишет два файла без общей транзакции и без этого написания операций |
| `meta-validate.py` + `.ps1` | В оба рантайма добавлен приём **полной** inline-регистрации Managed-формы: собственный корректный uuid, `Properties/Name`, `FormType=Managed` и те же отдельные файлы дескриптора и тела; legacy-формы (Ordinary, без uuid, без файлов) по-прежнему отказ 6a–6d, новые inline-входы разбираются парсером с запретом DOCTYPE/DTD | Канонический `cfe-transfer` пишет регистрацию формой источника, то есть inline для inline-источника; без приёма канонический вывод не проходит собственный валидатор. Правится валидатор, не писатель. Кандидат в upstream; тесты — `tools/tests/metadata-tools-regression.ps1` |
| `support_guard.py` | Режим — только из `SUPPORT_GUARD` в `.dev.env`, без `.v8-project.json`; нечитаемый `ParentConfigurations.bin` >32 байт — неизвестное состояние (`deny` отказ, `warn` предупреждение и продолжение, `off` осознанное продолжение), read-only статус возвращает «состояние поддержки не определено», файл ≤32 байт — снято с поддержки | Сознательно строже встроенных копий guard: у них приоритет `.dev.env`, но фолбэк `.v8-project.json` сохранён. Ответ одного инструмента не переносится на другой; унификация — отдельное решение |
| `cfe-diff.py` | Инвентарь шире отчёта апстрима: свои дочерние объекты любого вида, свойства из `<xr:PropertyState>`, добавленный `Content` подсистемы, отличия формы от `<BaseForm>`, рекурсивный поиск модулей, `Language` и типы вне карты не пропускаются, в конце — `[UNCLASSIFIED]` | Апстрим это молча пропускает, инвентаризация выходит неполной. Кандидат в upstream; закреплено `tools/tests/extension-tools-regression.py` |
| `cfe-transfer.py` | Порт `cfe-transfer.ps1`. Отклонения: явно выбранный adopted-ребёнок даёт MANUAL «adopted child…» вместо «нет записи» у апстрима (записей в обоих случаях 0 — диагностика строже); запись — одна staged-транзакция с **best-effort** откатом (бэкапы сохраняются при неудачном восстановлении), не crash-atomic | Диагностика сохранена сознательно; откат — локальная гарантия, а не обещание атомарности. Платформа/PowerShell в проверке не участвуют — только staged `meta-validate` |
| `cfe-borrow.py` | Отчёт следует семантике статусов канона, но не его байтам; новый XML — в экспортном стиле, существующий сохраняет BOM и переводы строк; конфликтные артефакты и бэкапы — локальные страховки; запись частичная (без отката и crash-atomic), `-Actualize` делает бэкап XML перед перезаписью. Локально строже канонический проход цепочки вложенных подсистем: источник каждого уровня читается и разбирается в батч-preflight до первой записи (канон проверяет только наличие файла) — обещание «плохой элемент не меняет расширение» сохранено, глобальной транзакции не вводится | Вложенное ограничение канона сохранено: переименованная колонка табличной части не разрешается по uuid. Не перенесено: `-Actualize -Object` для незаимствованного плоского объекта даёт `NOT BORROWED`, канон в Apply заимствует оболочку. Порт не сертифицирован: ветки закреплены focused-тестом, полного branch-by-branch аудита против канона и прогона на платформе нет |
| `db-run.py` | Флаги `-Out`, `-Wait`, `-ClientKind thin` | В пакетном режиме ошибки запуска видны только в `/Out`; `-Wait` возвращает код завершения клиента; `-ClientKind thin` запускает тонкий клиент — толстый к автономному серверу (`ibsrv`) не подключается |
| `db-create.py`, `db-load-dt.py`, `db-load-xml.py`, `db-update.py` (+ `ibcmd_connection()` в `_common/platform_args.py`) | Ветка `ibcmd` для базы в СУБД без кластера (`-Dbms`, `-DbServer`, `-DbName`, `-DbUser`, `-DbPassword`, `-IbcmdDataPath`, `-IbcmdTempPath`); `db-create` — `-Locale`, `-PageSize`; `db-update`/`db-load-xml` — `-SessionTerminate`; `db-load-xml -UpdateDB` применяет расширение | У апстрима ветка умеет только файловую базу. Только `.py`; `.ps1` остаются как в `main`; кандидат в upstream |
| `install-files-update.py` | Таймер systemd пользователя вместо задачи планировщика; зеркалирование на Python вместо `robocopy /MIR`, неизменённые файлы не перезаписываются; отказ на симлинках; `1cv8` — `PLATFORM_PATH/bin/1cv8` или `PLATFORM_PATH/1cv8` | У `.ps1` нет Linux-варианта; таймер, как и задача Windows, работает только в сеансе пользователя. В `content/commands/installfilesupdatescript.md` — абзац «**Linux.**» и раздел «Linux»; текст апстрима не тронут |
| `mxl-render.py` | Не порт GDI+: собственный приблизительный бэкенд (SVG + предустановленный headless Chrome/Chromium), метрики текста браузерные | PNG — эскиз; вердикт по ширине A4 считается по платформенным единицам, а не по пикселям; визуальный паритет с Windows не проверен. Настоящее отклонение, не кандидат в support |
| `meta-compile.py` | Целочисленные поля `schedule` проверяются по сырому значению (пробелы не обрезаются — как у канона), но класс цифр — ASCII `[0-9]`, тогда как `\d` в .NET шире | Канон всё равно конвертирует значение в ASCII-число, поэтому правило не расширяется; проверено `tools/tests/meta-compile-schedule-regression.py` |
| `_common/metadata_refs.py` | Наше: движок поиска и перезаписи ссылок для `meta-remove.py`, `meta-copy.py`, `meta-rename.py` — таблицы типов и производных префиксов, XML/BSL с границами идентификатора без учёта регистра, слоты форм, `<Properties>` корневой `Configuration.xml`. Перезапись покрывается изолированными фикстурами, без заявления паритета рантайма PowerShell | Не вендорский файл: сверяется с `_common/MetadataReferences.ps1` по таблицам и порядку обхода, а не «пинится» на коммит. Границы слова — Python `\w` (шире `\p{L}\p{Nd}_` на `No`/`Nl`): задокументированное расхождение, не заявка на точность |
| `_common/foreign_hint.py` | Наше: подсказка «чужой корень → нужный валидатор», общая для десяти портов валидаторов (каноническое тело семьи `foreign_validator_hint`); `meta-validate.py` получает её из апстрима | Не вендорский файл; при расхождении правится по каноническому телу в `*-validate.ps1` |
| `db-*.py`, `epf-build.py`, `epf-dump.py`, `stub-db-create.py`, `install-files-update.py`, `web_common.py` | `-InfoBasePath` / `INFOBASE_PATH` / `-TempBasePath` принимают bare `File="..."` / `File=...;`, составная строка соединения отвергается, `C:x` и кавычка внутри — отказ, хвостовые разделители срезаются (`_common/platform_args.py::clean_infobase_path`) | Канон `ConvertTo-CleanPath`. Ретраи и диагностика блокировок Windows (`_common/WindowsFs.ps1`, Restart Manager) в Python-порты не переносятся: на Linux ветка неприменима, и прогона на Windows мы не заявляем. Экранирование командной строки — отдельная тема, здесь оно не затрагивается |
| `overlay-grid.py` (навык `img-grid-analysis`) | Отклоняет `--cols <= 0` и `--rows < 0`, строит минимум одну строку сетки, выводит UTF-8 | Исправление ошибки; кандидат в support |

Оба новых общих помощника (`_common/metadata_refs.py`, `_common/foreign_hint.py`) — наш код: в шапке
каждого стоит `Licence and attribution: NOTICE.md …` и строка «Not upstream code», как у
`_common/platform_args.py`; атрибуция в `NOTICE.md` — в блоке «Hardened metadata Python entry points».

**Локальные Python-пары команд b02dde9.** `db-fetch.py`, `cfe-update-from-bin.py`, `meta-copy.py`,
`meta-rename.py` — наши порты команд, которые апстрим поставляет на PowerShell; все четыре входят в
`PORTED_COMMANDS` (`tools/tests/python-ports-regression.py`). Репозиторный инвентарь по-прежнему
считает tracked-файлы: намеренные новые пары проходят review/staging перед полным прогоном,
произвольные untracked WIP не считаются поставленными. Фикстуры и подменённые процессы —
`tools/tests/meta-copy-rename-python-regression.py`, `tools/tests/db-fetch-cfe-bin-python-regression.py`;
это не проверка рантайма PowerShell и не сертификация реальной платформой 1С. Операции с ИБ всё ещё
требуют подходящих внешних бинарников. `_common/WindowsFs.ps1` остаётся Windows-only исключением
`WINDOWS_ONLY_COMMON`: Python использует нативные файловые операции и списки argv, не переносит
диагностику Restart Manager. Нет рабочего обязательного рантайма — операция заблокирована,
ручная правка метаданных не разрешается. `_common/metadata_operations.py` — наша общая оркестрация
copy/rename: откат copy — best-effort, rename откатывает неудачные перемещения, но после ошибки
перезаписи ссылок сообщает выполненные стадии и может оставить частичный результат; это не общая
транзакция выгрузки и не crash-atomic. Текущий контракт — `docs/runtime-selection.md`.

**Документация портов** (правится вместе с ними): `content/skills/1c-metadata-manage/SKILL.md`,
`docs/{runtime-selection,CHANGELOG,edit-preview,cf-manage,template-manage,cfe-manage,db-manage}.md`,
`NOTICE.md`, `content/commands/installfilesupdatescript.md`; тесты — раздел ниже.

**Тесты портов:** `python-ports-regression.py`, `web-python-regression.py`, `extension-tools-regression.py`,
`validator-hints-regression.py`, `db-ports-upstream-regression.py`,
`form-emit-bridge-parity.py`, `cfe-transfer-python-regression.py`, `form-decompile-python-regression.py` и
фикстура `tools/tests/fixtures/epf-with-template/`; правило апстрима «ports: exactly the documented
commands have a Python peer» ослаблено до «у документированных команд есть `.py`».

## C. Собственные инструменты сверх апстрима

- `tools/1c-cfe-manage/scripts/cfe-build.ps1`, `cfe-build.py` и раздел о сборке в
  `content/skills/1c-metadata-manage/docs/cfe-manage.md` — сборка `.cfe` из XML через одноразовую базу;
  у апстрима то же делается цепочкой `db-ops` вручную.
- `tools/1c-db-ops/scripts/db-check.py` и раздел «Designer Checks» в
  `content/skills/1c-metadata-manage/docs/db-manage.md` — лестница проверок Конфигуратора из
  `content/rules/designer-batch-checks.md`; только Python, `.ps1` нет.

## D. Документация, точнее апстрима

Уточнения параметров и операций: скрипты совпадают с `main`, расходится только описание. Это
**кандидат в support**: при синхронизации берётся текст апстрима, уточнение переносится заново.

| Документ | Что уточнено |
|---|---|
| `docs/cf-manage.md` | Параметры `cf-init` (`-Synonym`, `-Version` и др.), операции `cf-edit` `set-panels` / `set-home-page` с форматом значения, параметры `cf-info` (`-Mode`, `-Section`, `-Limit`, `-Offset`, `-OutFile`), рецепт `cf-init → cf-info → cf-validate` |
| `docs/template-manage.md` | `-SetMainSKD` и тип `DataCompositionSchema` у `add-template` |
| `docs/skd-manage.md`, `tools/1c-skd-info/modes-reference.md` | `skd-info -Raw` — дословный текст запроса, без заголовков и усечения `-Limit`, с round-trip сценарием через `skd-edit -Operation set-query` |
| `docs/meta-manage.md` | Раздел о составных типах атрибутов (`+` в shorthand, массив в JSON DSL) |

## E. Правки внутри предложений апстрима

Принцип 3 нарушен здесь сознательно. При конфликте берётся текст апстрима и правка повторяется.

- `content/rules/subagents.md` — счётчик агентов, `allowParallel` и строки каталога для наших агентов;
  `content/rules/subagent-core.md` — список read-only агентов (`1c-extension-analyst`).
- `content/agents/arch-reviewer.md`, `developer.md`, `error-fixer.md` — описания сокращены; это
  удерживает суммарный бюджет описаний агентов (`-AgentDescriptionTotalMaxBytes`, 3072 байта) при трёх
  наших агентах. Исходная мотивация сокращения в репозитории не зафиксирована; при снятии исключения
  сначала пересчитать бюджеты `tools/validate-rules.ps1` — иначе он упадёт.
  Текущий расчёт (вручную, по алгоритму `Get-DescriptionText`): агенты 3059 из 3072, правила 11226 из
  11264, навыки **6088 из 6144** (запас 56). Потолок не поднимался, исключение не вводилось.
  Бюджет описаний навыков: у апстрима сумма 6126 при потолке 6144, наши шесть навыков добавляют 224
  (28–51 байт описания каждый). Чтобы добавить шесть наших навыков в общий бюджет, сокращены три
  второстепенных предложения описаний апстрима (раздел E); основной триггер каждого из этих трёх
  навыков сохранён.
- Описания навыков апстрима, сокращённые под общий бюджет описаний (потолок 6144, см. выше):
  `content/skills/1c-business-tests/SKILL.md` — убрано предложение «Optional: the model chooses when
  persistent regression coverage adds value beyond a focused result check.» (216 → 110 Б);
  `content/skills/1c-code-search/SKILL.md` — убрано «Use whenever a task needs to locate or read a
  fragment of BSL it does not yet have a path for.» (287 → 192 Б);
  `content/skills/transcribe/SKILL.md` — убран перечень расширений в конце (250 → 189 Б). Основной
  триггер каждого навыка сохранён, подробности есть в теле `SKILL.md`; правило бюджетов —
  `tools/validate-rules.ps1` (поднимать потолок он запрещает).
- `README.md` — счётчик агентов в дереве проекта (`описания 17 …`): у апстрима 14, у нас три своих
  агента. Строку читает `Test-ReadmeClaims` в `tools/validate-rules.ps1` (маркер `claim:subagent-count`)
  и сравнивает с числом `content/agents/*.md`; без правки валидатор фиксирует drift.
- `content/skills/1c-metadata-manage/SKILL.md` — строка маршрута «Databases» (таблица рантаймов — в
  `docs/runtime-selection.md`).
- `content/skills/1c-metadata-manage/NOTICE.md` — заголовок «Hardened metadata Python entry points» (без
  счёта) и замена фразы «Other tool commands remain PowerShell-only» на текущий реестр Python-пар,
  включая локальные `db-fetch`, `cfe-update-from-bin`, `meta-copy`, `meta-rename`; Windows-only
  `WindowsFs.ps1` остаётся отдельным неперенесённым помощником.
  Атрибуция и по-скриптовые пины апстрима (`29a3a9e`, `8c30363`, `44e9bbd`, `8656a98`, `168f10a`)
  сохранены как есть: это канонические next-merge-base для `cc-1c-skills`, а не ревизии набора правил.
- `content/skills/1c-metadata-manage/docs/edit-preview.md` — заголовок, `MetadataAddress.py`, пункт о
  Python-обёртке; `docs/cfe-manage.md` — заголовок и вводное предложение (Build) и уточнение про
  перезапись `Module.bsl` при `-Actualize`.
- `content/skills/1c-metadata-manage/docs/cf-manage.md` — строка команды `cf-info` и строки таблиц из
  раздела D; `docs/skd-manage.md` — строка `-Raw`; `docs/meta-manage.md` — валидатор EPF/ERF без `pwsh`.

## F. Известные ошибки апстрима

Кандидаты в support; до исправления обходятся.

- `1c-graph-metadata-mcp`: `explain_graph_entity` отвечает `not_found` на `node_id`, который сам выдал
  `resolve_graph_entity`; `get_object_dossier` смешивает слои конфигурации и расширения; нет процедур
  общих форм (`CommonForms/*/Ext/Form/Module.bsl`). Обход —
  `content/skills/1c-extension-analysis/SKILL.md → MCP usage`.
- `tools/tests/python-ports-regression.py`: проверка «docs: the skill documents the Python runtime»
  читает только `SKILL.md`, хотя таблица рантаймов теперь в `docs/runtime-selection.md` — у апстрима она
  падает; у нас читает оба файла (правка теста, не поведения инструментов).
