use sqlx::{MySqlPool, types::Json};
use time::OffsetDateTime;
use tower_sessions::{
    SessionStore,
    session::{Id, Record},
    session_store::{Error, Result},
};

#[derive(Clone, Debug)]
pub(crate) struct MysqlSessions(pub MySqlPool);

impl MysqlSessions {
    pub(crate) async fn refresh_expiry(
        &self,
        id: Id,
        deadline: OffsetDateTime,
    ) -> sqlx::Result<bool> {
        let result = sqlx::query(
            "UPDATE sessions SET expires_at = GREATEST(expires_at, ?)
             WHERE id = ? AND expires_at > UNIX_TIMESTAMP()",
        )
        .bind(deadline.unix_timestamp())
        .bind(id.to_string())
        .execute(&self.0)
        .await?;
        Ok(result.rows_affected() > 0)
    }
}

#[async_trait::async_trait]
impl SessionStore for MysqlSessions {
    async fn create(&self, record: &mut Record) -> Result<()> {
        sqlx::query("DELETE FROM sessions WHERE expires_at <= UNIX_TIMESTAMP()")
            .execute(&self.0)
            .await
            .map_err(backend_error)?;
        loop {
            let inserted =
                sqlx::query("INSERT INTO sessions (id, data, expires_at) VALUES (?, ?, ?)")
                    .bind(record.id.to_string())
                    .bind(Json(&record.data))
                    .bind(record.expiry_date.unix_timestamp())
                    .execute(&self.0)
                    .await;
            match inserted {
                Ok(_) => return Ok(()),
                Err(error)
                    if error
                        .as_database_error()
                        .is_some_and(|e| e.is_unique_violation()) =>
                {
                    record.id = Id::default();
                }
                Err(error) => return Err(backend_error(error)),
            }
        }
    }

    async fn save(&self, record: &Record) -> Result<()> {
        sqlx::query(
            "UPDATE sessions SET data = ?, expires_at = GREATEST(expires_at, ?)
             WHERE id = ? AND expires_at > UNIX_TIMESTAMP()",
        )
        .bind(Json(&record.data))
        .bind(record.expiry_date.unix_timestamp())
        .bind(record.id.to_string())
        .execute(&self.0)
        .await
        .map_err(backend_error)?;
        Ok(())
    }

    async fn load(&self, id: &Id) -> Result<Option<Record>> {
        let row: Option<(Json<_>, i64)> = sqlx::query_as(
            "SELECT data, expires_at FROM sessions WHERE id = ? AND expires_at > UNIX_TIMESTAMP()",
        )
        .bind(id.to_string())
        .fetch_optional(&self.0)
        .await
        .map_err(backend_error)?;
        row.map(|(Json(data), expires_at)| {
            let expiry_date = OffsetDateTime::from_unix_timestamp(expires_at)
                .map_err(|error| Error::Decode(error.to_string()))?;
            Ok(Record {
                id: *id,
                data,
                expiry_date,
            })
        })
        .transpose()
    }

    async fn delete(&self, id: &Id) -> Result<()> {
        sqlx::query("DELETE FROM sessions WHERE id = ?")
            .bind(id.to_string())
            .execute(&self.0)
            .await
            .map_err(backend_error)?;
        Ok(())
    }
}

fn backend_error(error: sqlx::Error) -> Error {
    Error::Backend(error.to_string())
}
