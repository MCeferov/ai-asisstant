# MIRA — Windows Desktop AI Assistant

Səslə idarə olunan masaüstü assistenti. Gemini Live ilə real vaxtda danışır,
Windows tətbiqlərini idarə edir və **hər əməliyyatı yerinə yetirdiyini
təsdiqləmədən uğur bildirmir**.

---

## MIRA-nı necə işə salmalı

### 1. Masaüstü qısayolu (normal istifadə)

Masaüstündəki **MIRA** ikonuna iki dəfə klikləyin. Terminal pəncərəsi açılmır.

Qısayol yoxdursa, bir dəfə yaradın:

```powershell
powershell -ExecutionPolicy Bypass -File install_shortcut.ps1
```

Bu, həm Masaüstündə, həm də Başlat menyusunda `MIRA` qısayolu yaradır.

**Qısayolun hədəfi:** `wscript.exe "C:\Users\Miri\Desktop\jarvis-windows\MIRA.vbs"`
**İş qovluğu:** `C:\Users\Miri\Desktop\jarvis-windows`

### 2. Terminalsız birbaşa işə salma

`MIRA.vbs` faylına iki dəfə klikləyin.

### 3. İnkişaf rejimi (loglar görünür)

```cmd
run.bat
```

və ya birbaşa:

```cmd
cd C:\Users\Miri\Desktop\jarvis-windows
py -3.12 main.py
```

### Dayandırmaq

- Pəncərədəki **✕ Çıxış** düyməsi
- Və ya pəncərəni bağlayın
- Tərsi hal üçün: `taskkill /IM pythonw.exe /F`

### Yenidən başlatmaq

Dayandırın, sonra qısayolu yenidən açın. MIRA vəziyyət saxlamır — təhlükəsizdir.

---

## İlk quraşdırma

```cmd
setup.bat
```

Bu, `venv` yaradır və asılılıqları quraşdırır. Sonra API açarını verin:

```cmd
copy .env.example .env
notepad .env
```

`.env` faylına açarınızı yazın:

```
MIRA_GEMINI_API_KEY=sizin_açarınız
```

Açarı https://aistudio.google.com/apikey ünvanından alın.
`.env` faylı git-ə düşmür və açar `config/api_keys.json`-a yazılmır.

Alternativ olaraq açarı proqramın ⚙ Tənzimləmələr pəncərəsindən də verə bilərsiniz.

---

## Səslə oyatma

Bu ifadələrdən biri MIRA-nı önə gətirir:

```
Mira · Hey Mira · Mira uyan · Uyan · Oyan · Wake up · Get up
```

Hamısı `agent/language.py` faylındakı `WAKE_PHRASES` siyahısında saxlanılır —
dəyişdirmək üçün yalnız o siyahını redaktə edin.

**Ləğv etmək:** `dayan`, `stop`, `ləğv et`, `iptal`, `bəsdir` — və ya `Esc`.
Cari tapşırıq dərhal dayandırılır.

**Təsdiq:** `bəli`, `hə`, `tamam` / `xeyr`, `yox`. Şübhəli halda rədd sayılır.

---

## Nə edə bilir

| Sahə | Nümunə əmr |
|---|---|
| Tətbiqlər | „WhatsApp-ı aç“, „Discord-u bağla“, „Steam-i önə gətir“ |
| WhatsApp | „Elvinə yaz ki sabah saat 8-də görüşürük“ |
| WhatsApp | „Kimdən mesaj gəlib?“, „son mesajları oxu“ |
| Discord | „Discord-da Frontend kanalını aç“, „son mesajları oxu“ |
| Steam | „CS2-ni işə sal“, „Cyberpunk-ı yüklə“, „CS2-ni sil“ |
| Brauzer | „Chrome-u aç və RTX 5070 qiymətlərinə bax“ |
| Ekran | „Ekranda nə yazılıb?“, „bu xəta pəncərəsi nədir?“ |
| Sistem | „Batareya neçə faizdir?“, „hava necədir?“ |
| Kamera | „Kameranı aç“, „əllə idarə edim“ — barmaqlarla siçan idarəsi |

---

## İnterfeys

Sol tərəfdə ikon zolağı (mikrofon, pauza, görmə, tənzimləmələr, çıxış), mərkəzdə
orb — rəngi və hərəkəti vəziyyəti göstərir (dinləyir, düşünür, icra edir,
danışır, xəta, pauza; orba klik — dayandır/davam), altında söhbət, ən aşağıda
daxiletmə sahəsi və sürətli əməliyyatlar. Sistem məlumatı (mikrofon, CPU, RAM,
batareya, saat) başlıqdakı kompakt çiplərdədir.

## Görmə və əl ilə idarə (kamera)

„Kameranı aç“ deyin, sol zolaqdakı kamera düyməsini və ya **F7** basın. Sağda
**Görmə** kartı açılır: təbii, effektsiz kamera görüntüsü, „Mənə bax“ (MIRA
kadrı görüb təsvir edir), **Böyüt**, **Ayrı pəncərə**, **—** (kiçik status
çipinə yığır, video çəkilmir). MIRA kiçildiləndə görüntü avtomatik kiçik üzən
pəncərəyə keçir — əl ilə başqa proqramları idarə edərkən görünür qalır.

| Jest | Nəticə |
|---|---|
| Açıq ovuc | Kursor (barmaq dibləri ilə izlənir — klik zamanı tullanmır) |
| Baş + şəhadət barmağını qısa sıxmaq | Sol klik (iki dəfə — iki klik) |
| Sıxıb saxlamaq (≥0.35 s) | Sürükləmə |
| Baş + orta barmaq | Sağ klik |
| ✌ (şəhadət + orta yuxarı) | Sürüşdürmə — əli yuxarı/aşağı aparın |
| Yumruq | Pauza — kursor yerində qalır |

Əlin üzərində yalnız kiçik nişangah görünür; ətrafındakı halqa barmaqlar klik
həddinə yaxınlaşdıqca dolur. Əl görünməyəndə izləmə saniyədə 8 dəfəyə enir.

Bağlamaq: Görmə kartındakı **✕**, **F7** və ya „kameranı bağla“.

---

## Öyrənmə (özünü inkişaf etdirmə)

MIRA öz kodunu dəyişmir — öz davranışını yaddaş vasitəsilə düzəldir:

- **Kontaktlar avtomatik öyrənilir.** „Elnur“a yazanda açılan söhbətin
  başlığı „Elnur Hüseynov“dursa, bu əlaqə yadda qalır. Növbəti dəfə „hansı
  Elnur?“ sualı verilmir. Kontakt adı dəyişsə, köhnə əlaqə avtomatik silinir.
- **Dərslər.** Onu düzəldəndə („yox, mən X dedim“) və ya bir üsul alınmayıb
  başqası alınanda, model dərsi `memory/memory.json`-un `lessons` bölməsinə
  yazır. Hər yeni sessiyada bu dərslər sistem təlimatına əlavə olunur.
- Silmək üçün: „bu qaydanı unut“ deyin və ya `memory/memory.json`-dan silin.

## Model

Default `models/gemini-3.8-live` (`config/api_keys.json` → `live_model` ilə
dəyişdirilə bilər). Azərbaycan dilində 6 səsli əmrlə ölçülüb: köhnə
`gemini-2.5-flash-native-audio` 5/6 düzgün anladı və nitq bitəndən 1.7–2.6 s
sonra reaksiya verdi; `gemini-3.8-live` 6/6 düzgün anladı və 0.6–0.8 s-də
reaksiya verdi. Bağlantı kəsiləndə söhbət konteksti bərpa olunur və uzun
söhbətlər 15 dəqiqə limitinə düşmür.
Tənzimləmə (`config/api_keys.json`): `hand_frame_margin` (çərçivə, 0.18),
`hand_pinch_on_ratio` / `hand_pinch_off_ratio` (sıxma həssaslığı),
`hand_filter_min_cutoff` / `hand_filter_beta` (titrəmə ↔ gecikmə).

---

## Təhlükəsizlik

**İcazə səviyyələri.** Hər alət üç səviyyədən birindədir:

- **SAFE** — oxuma və geri qaytarıla bilən əməliyyatlar. Təsdiq istəmir.
- **SENSITIVE** — kənara görünən əməliyyatlar (mesaj göndərmə, əmr icrası).
  Təsdiq istəyir; ⚙ Tənzimləmələrdən söndürülə bilər.
- **DESTRUCTIVE** — silmə (oyun silmək). **Həmişə** təsdiq istəyir və bunu
  söndürmək mümkün deyil.

Təsdiq həmişə **konkret əməliyyata** bağlıdır — bir „bəli“ başqa əməliyyatı
avtorizə etmir.

**Sistem əmrləri.** `run_system_command` yalnız icazə siyahısındakı diaqnostika
əmrlərini işlədir (`ipconfig`, `ping`, `tasklist`, `systeminfo`, `whoami`,
`hostname`, `netstat`, `nslookup`, `getmac`, `where`, `ver`). `shell=True` heç
yerdə işlədilmir, ona görə `&`, `|`, `$()` kimi simvollar sadəcə mətn sayılır.

**Sirlər.** `.env` və `config/api_keys.json` git-də izlənmir. Açarlar loglara
düşmür.

---

## Asılılıqlar

`requirements.txt` faylında. Python **3.12** tələb olunur (mediapipe və
opencv üçün 3.14 hələ təkərlər (wheels) təqdim etmir).

Windows avtomatikası üçün əlavə paket lazım deyil: pəncərə/proses idarəsi
`ctypes`, OCR isə `winsdk` üzərindən Windows-un öz offline mühərriki ilə işləyir.

---

## Mühit dəyişənləri

| Dəyişən | Məcburi | Təsvir |
|---|---|---|
| `MIRA_GEMINI_API_KEY` | bəli | Gemini API açarı |
| `MIRA_YOUTUBE_API_KEY` | xeyr | YouTube kanal hesabatı üçün |
| `MIRA_DEBUG` | xeyr | `1` — ətraflı loglar, kamera diaqnostikası |

---

## Quruluş

```
main.py              Gemini Live sessiyası, səs boru xətti, alət dispetçeri
ui.py                Masaüstü interfeysi
agent/
  registry.py        Alət reyestri, icazələr, dispetçer
  task.py            Tapşırıq vəziyyəti, ləğvetmə, təsdiq
  language.py        Azərbaycan dili: wake/cancel ifadələri, şəkilçi normalizasiyası
  tools.py           Bütün alətlərin tərifi
computer/
  desktop.py         Pəncərə, proses, DPI
  input.py           Klaviatura və siçan (Unicode yazı)
  screen.py          Ekran görüntüsü və OCR
  uia.py             Accessibility ağacı
integrations/
  messaging.py       WhatsApp və Discord
  steam.py           Steam kitabxanası
actions/             Hava, sistem, brauzer, media, ekran analizi
services/            Səs, kamera, bildirişlər, məkan
tests/               Təhlükəsizlik, dil və agent testləri
```

---

## Testlər

```cmd
py -3.12 tests\run_all.py
```

Testlər kamera, mikrofon, WhatsApp və şəbəkə olmadan işləyir: sintetik əl
pozaları, sintetik OCR qutuları, saxta Gemini sessiyası (`test_live_loop.py`)
və müvəqqəti fayllar.

## Xatırlatmalar, media, tarixçə

- **Xatırlatmalar:** „10 dəqiqədən sonra xatırlat ki…“, „saat 18:30-da de ki…“,
  „hansı xatırlatmalarım var?“, „xatırlatmanı ləğv et“. `memory/reminders.json`-da
  saxlanılır; MIRA bağlı olanda vaxtı keçənlər növbəti açılışda deyilir.
- **Media və səs:** „musiqini dayandır“, „növbəti mahnı“, „səsi artır“,
  „səsi 30 et“, „səssiz et“ — Spotify, YouTube və digər oynadıcılarda işləyir.
- **Söhbət tarixçəsi:** son söhbət açılışda göstərilir və yeni sessiyaya kontekst
  kimi verilir (`memory/history.jsonl`, son 400 sətir). Söndürmək:
  `config/api_keys.json` → `"save_history": false`; silmək: „söhbət tarixçəsini sil“.

---

## Problemlərin həlli

**Pəncərə açılmır.** `run.bat` ilə işə salın — xəta konsolda görünəcək.

**„Bağlantı kəsildi“.** API açarını və internet bağlantısını yoxlayın.
Açar yanlışdırsa ⚙ Tənzimləmələrdən yeniləyin.

**Mikrofon işləmir.** Windows → Parametrlər → Məxfilik → Mikrofon bölməsində
masaüstü tətbiqlərinə icazə verilib-verilmədiyini yoxlayın. Pəncərədəki
🎙 Mikrofon düyməsinin bağlı olmadığını yoxlayın.

**Mesaj göndərilmir.** WhatsApp/Discord-un açıq və giriş edilmiş olduğundan
əmin olun. MIRA söhbətin doğru olduğunu başlıqdan, göndərilməni isə yazı
sahəsinin boşalmasından yoxlayır — təsdiqləyə bilməsə bunu açıq deyir. Eyni
adlı bir neçə kontakt varsa, hansı olduğunu soruşur — tam adı deyin.

**Əl idarəsi ləngdir.** Önizləmədəki FPS 20-dən aşağıdırsa kamera başqa
proqram tərəfindən istifadə olunur və ya işıq azdır. `camera_capture_width/height`
640×480 qalsın — bir çox veb-kamera 720p-də cəmi 1–10 FPS verir.

**Kursor səhv yerə klikləyir.** Displey miqyası dəyişibsə MIRA-nı yenidən
başladın — DPI proqram başlayanda bir dəfə oxunur.

**Steam oyunu tapılmır.** Yalnız quraşdırılmış oyunlar görünür.
„Steam-də hansı oyunlarım var?“ deyib siyahını yoxlayın.
