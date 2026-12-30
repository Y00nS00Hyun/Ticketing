-- 버전 1의 앱이 만든 자료 파일. 구조를 바꾼 뒤에도 그대로 열려야 한다.
PRAGMA user_version = 1;
BEGIN TRANSACTION;
CREATE TABLE history (
    id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    final_state TEXT NOT NULL,
    payload TEXT NOT NULL
);
INSERT INTO "history" VALUES('cccccccccccccccccccccccccccccccc','dddddddddddddddddddddddddddddddd','2027-01-20T09:00:00.000000+00:00','COMPLETED','{"id":"cccccccccccccccccccccccccccccccc","plan_id":"dddddddddddddddddddddddddddddddd","provider":"keyescape","title":"지난 예약","reservation_date":null,"party_size":1,"final_state":"COMPLETED","reason":"","started_at":"2027-01-20T18:00:00+09:00","finished_at":"2027-01-20T18:00:00+09:00","steps":[{"at":"2027-01-20T18:00:00+09:00","from_state":"IDLE","to_state":"INITIALIZING","reason":""}]}');
CREATE TABLE opening_rules (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    branch TEXT NOT NULL,
    payload TEXT NOT NULL,
    UNIQUE (provider, branch)
);
INSERT INTO "opening_rules" VALUES('cc91837c52c840a19869aad753a0012c','keyescape','LOG_IN 1','{"id":"cc91837c52c840a19869aad753a0012c","provider":"keyescape","branch":"LOG_IN 1","days_before":null,"open_time":"10:00:00","source":"https://www.keyescape.com/reservation.php","checked_on":"2026-12-29"}');
INSERT INTO "opening_rules" VALUES('ece90952d92f4470b9c7a396458d6c2b','keyescape','LOG_IN 2','{"id":"ece90952d92f4470b9c7a396458d6c2b","provider":"keyescape","branch":"LOG_IN 2","days_before":null,"open_time":"10:00:00","source":"https://www.keyescape.com/reservation.php","checked_on":"2026-12-29"}');
INSERT INTO "opening_rules" VALUES('f7c5a204d2c242bda851e15a4cb04ad6','keyescape','STATION','{"id":"f7c5a204d2c242bda851e15a4cb04ad6","provider":"keyescape","branch":"STATION","days_before":null,"open_time":"11:30:00","source":"https://www.keyescape.com/reservation.php","checked_on":"2026-12-29"}');
CREATE TABLE plans (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    opening_at TEXT NOT NULL,
    armed INTEGER NOT NULL,
    payload TEXT NOT NULL
);
INSERT INTO "plans" VALUES('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','keyescape','2027-01-20T09:00:00.000000+00:00',1,'{"id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","provider":"keyescape","reservation_type":"TIME_SLOT_BASED","branch":"강남점","product_name":"쓰던 예약","reservation_date":"2027-01-27","alternative_dates":[],"opening_datetime":"2027-01-20T18:00:00+09:00","preferred_time_slots":["19:00:00"],"alternative_time_slots":[],"party_size":1,"price_limit":null,"reservation_url":"https://www.keyescape.com/reservation.php","availability_status":"UNKNOWN","notification_preferences":{"lead_seconds":[600,180,60,10],"desktop":true,"sound":true},"seat_preferences":{"stage_side":"auto","weight_stage":60,"weight_center":40,"weight_aisle":0,"weight_grade":0,"weight_area":50,"grade_priority":[],"preferred_area":null,"require_adjacent":true,"max_candidates":5},"memo":"","armed":true}');
CREATE TABLE presets (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    payload TEXT NOT NULL
);
INSERT INTO "presets" VALUES('bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb','주말','{"id":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","name":"주말","provider":"keyescape","reservation_type":"TIME_SLOT_BASED","branch":"강남점","product_name":"쓰던 예약","preferred_time_slots":["19:00:00"],"alternative_time_slots":[],"party_size":1,"price_limit":null,"reservation_url":"","notification_preferences":{"lead_seconds":[600,180,60,10],"desktop":true,"sound":true},"seat_preferences":{"stage_side":"auto","weight_stage":60,"weight_center":40,"weight_aisle":0,"weight_grade":0,"weight_area":50,"grade_priority":[],"preferred_area":null,"require_adjacent":true,"max_candidates":5}}');
CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
INSERT INTO "settings" VALUES('flag:opening-rules-seeded','true');
INSERT INTO "settings" VALUES('app','{"open_with":"app","browser":"chromium","keep_login":false,"login_lead_minutes":25,"use_time_correction":true,"resume_armed_plans":true,"seat_preferences":{"stage_side":"auto","weight_stage":60,"weight_center":40,"weight_aisle":0,"weight_grade":0,"weight_area":50,"grade_priority":[],"preferred_area":null,"require_adjacent":true,"max_candidates":5},"party_size":2,"providers":{"keyescape":{"enabled":true,"capabilities":{"observe_page":true}}}}');
CREATE INDEX plans_by_opening ON plans(opening_at);
CREATE INDEX history_by_time ON history(finished_at);
COMMIT;
