use crate::settings::Values;
use std::{
    env,
    path::{Path, PathBuf},
};

fn workspace(exe: &Path, is_dir: impl Fn(&Path) -> bool) -> Option<PathBuf> {
    exe.ancestors()
        .skip(1)
        .find(|root| {
            ["common", "app", "store", "plugins"]
                .iter()
                .all(|f| is_dir(&root.join(f)))
        })
        .map(Path::to_owned)
}
fn expand_user(p: PathBuf) -> PathBuf {
    if let Ok(rest) = p.strip_prefix("~")
        && let Some(user) = env::home_dir()
    {
        return user.join(rest);
    }
    p
}
fn find_home(named: Option<PathBuf>, detect: impl FnOnce() -> Option<PathBuf>) -> Option<PathBuf> {
    named
        .filter(|p| !p.as_os_str().is_empty())
        .map(expand_user)
        .or_else(detect)
}
pub fn home() -> Option<PathBuf> {
    find_home(env::var_os("LIMINAL_HOME").map(PathBuf::from), || {
        workspace(&env::current_exe().ok()?, Path::is_dir)
    })
}

// Expand one pass, preserving unknown names. Never enumerate the environment.
fn expand(mut s: &str, lookup: impl Fn(&str) -> Option<String>) -> String {
    let mut out = String::new();
    while let Some(i) = s.find(['$', '%']) {
        out.push_str(&s[..i]);
        s = &s[i..];
        let (a, b, end) = if let Some(rest) = s.strip_prefix('%') {
            let Some(n) = rest.find('%') else { break };
            (1, n + 1, n + 2)
        } else if let Some(rest) = s.strip_prefix("${") {
            let Some(n) = rest.find('}') else { break };
            (2, n + 2, n + 3)
        } else {
            let n = s[1..]
                .find(|c: char| !c.is_ascii_alphanumeric() && c != '_')
                .map_or(s.len(), |i| i + 1);
            (1, n, n)
        };
        if a < b
            && let Some(value) = lookup(&s[a..b])
        {
            out.push_str(&value);
        } else {
            out.push_str(&s[..end]);
        }
        s = &s[end..];
    }
    out.push_str(s);
    out
}
fn resolve(named: &str, root: Option<PathBuf>, user: Option<PathBuf>) -> Option<PathBuf> {
    let path = Path::new(if named.is_empty() { "log" } else { named });
    if path.is_absolute() {
        return Some(path.into());
    }
    root.or_else(|| user.map(|u| u.join("LiminalData")))
        .map(|p| p.join(path))
}
/// Pass settings::effective's output. Relative overrides belong to the workspace.
pub fn log_dir(values: &Values) -> Option<PathBuf> {
    let named = values.get("LIMINAL_LOG_DIR").map_or("", |s| s.trim());
    let path = expand_user(expand(named, |key| env::var(key).ok()).into());
    resolve(path.to_str()?, home(), env::home_dir())
}
#[test]
fn workspace_and_log_folder() {
    assert_eq!(
        find_home(Some("named".into()), || Some("detected".into())),
        Some("named".into())
    );
    assert_eq!(
        expand("%BASE%/$BASE/${BASE}/$unknown", |key| (key == "BASE")
            .then(|| "dir".into())),
        "dir/dir/dir/$unknown"
    );
    let root = Path::new("root");
    let found = workspace(Path::new("root/app/bin/test"), |p| p.parent() == Some(root));
    assert_eq!(found.as_deref(), Some(root));
    assert!(workspace(Path::new("root/app/bin/test"), |p| !p.ends_with("plugins")).is_none());
    assert_eq!(resolve("", found.clone(), None), Some(root.join("log")));
    assert_eq!(resolve("custom", found, None), Some(root.join("custom")));
    assert_eq!(
        resolve("", None, Some(root.into())),
        Some(root.join("LiminalData/log"))
    );
}
