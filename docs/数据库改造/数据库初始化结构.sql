-- 安设智编企业库初始化结构。单域 SQLite，未包含任何业务数据。

CREATE TABLE api_keys(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,label TEXT NOT NULL,token_hash TEXT UNIQUE NOT NULL,scopes TEXT NOT NULL,expires REAL NOT NULL,disabled INTEGER NOT NULL DEFAULT 0);

CREATE TABLE audit(id INTEGER PRIMARY KEY AUTOINCREMENT,at REAL NOT NULL,actor TEXT NOT NULL,action TEXT NOT NULL,target TEXT NOT NULL,outcome TEXT NOT NULL,ip TEXT NOT NULL,device TEXT NOT NULL);

CREATE TABLE audit_seals(audit_id INTEGER PRIMARY KEY,previous TEXT NOT NULL,digest TEXT NOT NULL);

CREATE TABLE categories(id TEXT PRIMARY KEY,name TEXT NOT NULL,parent_id TEXT NOT NULL DEFAULT '');

CREATE TABLE document_details(document_id TEXT PRIMARY KEY,category_id TEXT NOT NULL DEFAULT '',deleted INTEGER NOT NULL DEFAULT 0);

CREATE TABLE document_metadata(document_id TEXT NOT NULL,revision INTEGER NOT NULL,body BLOB NOT NULL,PRIMARY KEY(document_id,revision));

CREATE TABLE documents(id TEXT PRIMARY KEY,name TEXT NOT NULL,department TEXT NOT NULL,classification TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'draft',current_revision INTEGER NOT NULL);

CREATE TABLE feeds(id TEXT PRIMARY KEY,name TEXT NOT NULL,url TEXT NOT NULL,kind TEXT NOT NULL,enabled INTEGER NOT NULL DEFAULT 1,last_checked REAL NOT NULL DEFAULT 0,next_check REAL NOT NULL DEFAULT 0,error TEXT NOT NULL DEFAULT '',lease_until REAL NOT NULL DEFAULT 0);

CREATE TABLE grants(document_id TEXT NOT NULL,user_id TEXT NOT NULL,mode TEXT NOT NULL,PRIMARY KEY(document_id,user_id));

CREATE TABLE job_inputs(id TEXT PRIMARY KEY,body BLOB NOT NULL);

CREATE TABLE job_results(id TEXT PRIMARY KEY,body BLOB NOT NULL);

CREATE TABLE messages(id TEXT PRIMARY KEY,author_id TEXT NOT NULL,content TEXT NOT NULL,reply TEXT NOT NULL DEFAULT '',created REAL NOT NULL);

CREATE TABLE notices(id TEXT PRIMARY KEY,title TEXT NOT NULL,content TEXT NOT NULL,audience TEXT NOT NULL,created REAL NOT NULL);

CREATE TABLE operations(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,kind TEXT NOT NULL,state TEXT NOT NULL,progress TEXT NOT NULL,created REAL NOT NULL,updated REAL NOT NULL);

CREATE TABLE orders(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,plan_id TEXT NOT NULL,period TEXT NOT NULL,amount_cents INTEGER NOT NULL,days INTEGER NOT NULL,entitlements TEXT NOT NULL,status TEXT NOT NULL,trade_no TEXT UNIQUE,created REAL NOT NULL,paid_at REAL,expires REAL NOT NULL);
CREATE INDEX IF NOT EXISTS orders_expiry ON orders(expires) WHERE status='pending';

CREATE TABLE organizations(id TEXT PRIMARY KEY,name TEXT NOT NULL,owner_id TEXT NOT NULL,seats INTEGER NOT NULL DEFAULT 1);

CREATE TABLE plans(id TEXT PRIMARY KEY,name TEXT NOT NULL,price_cents INTEGER NOT NULL,days INTEGER NOT NULL, annual_price_cents INTEGER NOT NULL DEFAULT 0, entitlements TEXT NOT NULL DEFAULT '{}', active INTEGER NOT NULL DEFAULT 1);

CREATE TABLE regulation_identity(issuer TEXT NOT NULL,identity TEXT NOT NULL,document_id TEXT NOT NULL,version_rank TEXT NOT NULL DEFAULT '',PRIMARY KEY(issuer,identity));

CREATE TABLE revisions(document_id TEXT NOT NULL,revision INTEGER NOT NULL,blob TEXT NOT NULL,sha256 TEXT NOT NULL,body BLOB NOT NULL,created REAL NOT NULL,PRIMARY KEY(document_id,revision));

CREATE TABLE sessions(token_hash TEXT PRIMARY KEY,user_id TEXT NOT NULL,expires REAL NOT NULL);

CREATE TABLE snapshots(id TEXT PRIMARY KEY,feed_id TEXT NOT NULL,url TEXT NOT NULL,sha256 TEXT NOT NULL,at REAL NOT NULL,body BLOB NOT NULL,document_id TEXT NOT NULL DEFAULT '',changed INTEGER NOT NULL DEFAULT 1);

CREATE TABLE subscriptions(user_id TEXT PRIMARY KEY,plan_id TEXT NOT NULL,expires REAL NOT NULL,entitlements TEXT NOT NULL);

CREATE TABLE users(id TEXT PRIMARY KEY,name TEXT NOT NULL,role TEXT NOT NULL,department TEXT NOT NULL,token_hash TEXT UNIQUE NOT NULL,disabled INTEGER DEFAULT 0,expires REAL NOT NULL,plan TEXT DEFAULT '', offboarded_at REAL NOT NULL DEFAULT 0, archived_at REAL NOT NULL DEFAULT 0, username TEXT, password BLOB, org_id TEXT NOT NULL DEFAULT '', parent_id TEXT NOT NULL DEFAULT '');

CREATE INDEX catalog_repeal_events ON audit(id DESC, target) WHERE action='official_repeal';
CREATE INDEX snapshot_url ON snapshots(url,at);

CREATE UNIQUE INDEX users_username ON users(username) WHERE username IS NOT NULL;

CREATE TABLE IF NOT EXISTS recovery_emails(
    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    email_tag BLOB NOT NULL UNIQUE, masked TEXT NOT NULL, verified_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS recovery_challenges(
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    purpose TEXT NOT NULL CHECK(purpose IN ('bind','reset')),
    email_tag BLOB NOT NULL, nonce BLOB NOT NULL, code_tag BLOB NOT NULL,
    sent_at REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(user_id,purpose)
);
CREATE TRIGGER IF NOT EXISTS invalidate_recovery
AFTER UPDATE OF username,password,disabled,offboarded_at,archived_at,role ON users
BEGIN
    DELETE FROM recovery_challenges WHERE user_id=NEW.id;
    DELETE FROM recovery_emails WHERE user_id=NEW.id
      AND (NEW.offboarded_at<>0 OR NEW.archived_at<>0 OR NEW.password IS NULL
           OR NEW.username IS NOT OLD.username);
END;
