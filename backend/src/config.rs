use std::{
    collections::HashMap,
    net::{AddrParseError, SocketAddr},
    path::PathBuf,
};

use crate::identity::Credentials;

const DEFAULT_STATIC_DIR: &str = "../frontend/dist";

#[derive(Debug)]
pub struct Config {
    pub database_url: String,
    pub python_url: String,
    pub bind_address: SocketAddr,
    pub static_dir: PathBuf,
}

#[derive(Debug, thiserror::Error)]
pub enum ConfigError {
    #[error("missing or empty {key} from the environment variables")]
    Missing { key: String },
    #[error("the {key} is invalid due to: {reason}")]
    Invalid { key: String, reason: String },
}

pub fn load_config(vars: &HashMap<String, String>) -> Result<Config, ConfigError> {
    let database_url = read_env(vars, "DATABASE_URL")?;
    let python_url = read_env(vars, "PYTHON_URL")?;

    let bind_address = read_env(vars, "BIND_ADDR")?
        .parse()
        .map_err(|e: AddrParseError| ConfigError::Invalid {
            key: String::from("BIND_ADDR"),
            reason: e.to_string(),
        })?;

    let static_dir = read_env(vars, "STATIC_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|_| PathBuf::from(DEFAULT_STATIC_DIR));

    Ok(Config {
        database_url,
        python_url,
        bind_address,
        static_dir,
    })
}

pub fn load_admin_seed(vars: &HashMap<String, String>) -> Result<Option<Credentials>, ConfigError> {
    let email = vars
        .get("ADMIN_SEED_EMAIL")
        .filter(|value| !value.is_empty());
    let password = vars
        .get("ADMIN_SEED_PASSWORD")
        .filter(|value| !value.is_empty());
    match (email, password) {
        (None, None) => Ok(None),
        (Some(email), Some(password)) => Ok(Some(Credentials {
            email: email.clone(),
            password: password.clone(),
        })),
        _ => Err(ConfigError::Missing {
            key: if email.is_none() {
                "ADMIN_SEED_EMAIL"
            } else {
                "ADMIN_SEED_PASSWORD"
            }
            .into(),
        }),
    }
}

fn read_env(vars: &HashMap<String, String>, key: &str) -> Result<String, ConfigError> {
    vars.get(key)
        .filter(|value| !value.trim().is_empty())
        .cloned()
        .ok_or_else(|| ConfigError::Missing {
            key: String::from(key),
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    const REQUIRED: [&str; 3] = ["DATABASE_URL", "PYTHON_URL", "BIND_ADDR"];

    fn full_vars() -> HashMap<String, String> {
        HashMap::from([
            ("DATABASE_URL".to_string(), "mysql://x".to_string()),
            (
                "PYTHON_URL".to_string(),
                "http://127.0.0.1:8000".to_string(),
            ),
            ("BIND_ADDR".to_string(), "127.0.0.1:3000".to_string()),
        ])
    }

    fn with(key: &str, value: &str) -> HashMap<String, String> {
        let mut vars = full_vars();
        vars.insert(key.to_string(), value.to_string());
        vars
    }

    #[test]
    fn loads_every_field_when_all_present() {
        let config = load_config(&full_vars()).unwrap();

        assert_eq!(config.database_url, "mysql://x");
        assert_eq!(config.python_url, "http://127.0.0.1:8000");
        assert_eq!(config.bind_address, "127.0.0.1:3000".parse().unwrap());
    }

    #[test]
    fn fails_when_any_required_key_is_missing() {
        for key in REQUIRED {
            let mut vars = full_vars();
            vars.remove(key);

            let result = load_config(&vars);
            assert!(
                matches!(&result, Err(ConfigError::Missing { key: k }) if k == key),
                "{key}: {result:?}"
            );
        }
    }

    #[test]
    fn fails_when_any_required_key_is_blank() {
        for key in REQUIRED {
            let result = load_config(&with(key, "  "));
            assert!(
                matches!(&result, Err(ConfigError::Missing { key: k }) if k == key),
                "{key}: {result:?}"
            );
        }
    }

    #[test]
    fn fails_when_bind_addr_malformed() {
        let result = load_config(&with("BIND_ADDR", "nestotamo"));
        assert!(matches!(result, Err(ConfigError::Invalid { key, .. }) if key == "BIND_ADDR"));
    }

    #[test]
    fn seed_is_optional_but_requires_both_values_and_preserves_password() {
        let mut vars = HashMap::new();
        assert!(load_admin_seed(&vars).unwrap().is_none());
        vars.insert("ADMIN_SEED_EMAIL".into(), "".into());
        vars.insert("ADMIN_SEED_PASSWORD".into(), "".into());
        assert!(load_admin_seed(&vars).unwrap().is_none());
        vars.insert("ADMIN_SEED_PASSWORD".into(), "  example phrase  ".into());
        assert!(
            matches!(load_admin_seed(&vars), Err(ConfigError::Missing { key }) if key == "ADMIN_SEED_EMAIL")
        );
        vars.insert("ADMIN_SEED_EMAIL".into(), "seed@example.org".into());
        let credentials = load_admin_seed(&vars).unwrap().unwrap();
        assert_eq!(credentials.email, "seed@example.org");
        assert_eq!(credentials.password, "  example phrase  ");
        vars.remove("ADMIN_SEED_PASSWORD");
        assert!(
            matches!(load_admin_seed(&vars), Err(ConfigError::Missing { key }) if key == "ADMIN_SEED_PASSWORD")
        );
    }

    #[test]
    fn static_dir_defaults_when_unset() {
        let config = load_config(&full_vars()).unwrap();
        assert_eq!(config.static_dir, PathBuf::from(DEFAULT_STATIC_DIR));
    }

    #[test]
    fn static_dir_defaults_when_blank() {
        let config = load_config(&with("STATIC_DIR", " ")).unwrap();
        assert_eq!(config.static_dir, PathBuf::from(DEFAULT_STATIC_DIR));
    }

    #[test]
    fn static_dir_can_be_overridden() {
        let config = load_config(&with("STATIC_DIR", "C:/somewhere/dist")).unwrap();
        assert_eq!(config.static_dir, PathBuf::from("C:/somewhere/dist"));
    }
}
