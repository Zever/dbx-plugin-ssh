use super::{optional_string, string_field, validate_host_field, Value};

/// Logical connection identity plus the host-provided runtime dial target.
/// Non-SSH saved connections use this small lifecycle shape instead of the
/// SSH credential parser; the logical endpoint remains the UI identity while
/// TCP traffic always targets `runtime_host:runtime_port`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RuntimeEndpoint {
    pub connection_id: String,
    pub protocol: String,
    pub host: String,
    pub port: u16,
    pub runtime_host: String,
    pub runtime_port: u16,
}

impl RuntimeEndpoint {
    pub fn from_lifecycle_params(params: &Value) -> Result<Self, String> {
        let connection = params
            .get("connection")
            .and_then(Value::as_object)
            .ok_or("Missing connection payload")?;
        let connection_id = string_field(connection, "id")?;
        let protocol = optional_string(
            connection.get("external_config").and_then(Value::as_object),
            "protocol",
        );
        // 串口为本机设备，无 TCP 语义（连接表单对 serial 隐藏 host/port），跳过 TCP 端点强校验。
        if protocol == "serial" {
            return Ok(Self {
                connection_id,
                protocol,
                host: String::new(),
                port: 0,
                runtime_host: String::new(),
                runtime_port: 0,
            });
        }
        let host = validate_host_field(string_field(connection, "host")?)?;
        let port = connection
            .get("port")
            .and_then(Value::as_u64)
            .and_then(|value| u16::try_from(value).ok())
            .filter(|value| *value > 0)
            .ok_or("Connection port must be between 1 and 65535")?;
        let runtime = params.get("runtime").and_then(Value::as_object);
        let runtime_host = optional_string(runtime, "host");
        let runtime_port = runtime
            .and_then(|value| value.get("port"))
            .and_then(Value::as_u64)
            .and_then(|value| u16::try_from(value).ok())
            .filter(|value| *value > 0)
            .unwrap_or(port);
        Ok(Self {
            connection_id,
            protocol: match protocol.as_str() {
                // M32-B：rdp 连接记录与 telnet/vnc 同走非 SSH 生命周期
                // （test 探测 / connect 直通），不进 SSH 凭据解析。
                "telnet" | "vnc" | "rdp" => protocol,
                _ => "ssh".to_string(),
            },
            host: host.clone(),
            port,
            runtime_host: if runtime_host.is_empty() {
                host
            } else {
                runtime_host
            },
            runtime_port,
        })
    }
}
