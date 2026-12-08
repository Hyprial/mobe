//! Android KeyStore (`AES/GCM/NoPadding`) sealed `SecretVault` implementation.
//!
//! Decisions (W4b `feat/tauri-mobile-shell`, 2026-12-07):
//! - Generates or retrieves a 256-bit AES-GCM master wrapping key in
//!   `AndroidKeyStore` under alias `"app.mobe.mobile.vault.master"` via JNI.
//! - Each secret entry is sealed with a fresh 96-bit IV and 128-bit GCM auth
//!   tag into an `0600` atomic JSON envelope (`vault-sealed.json`) inside the
//!   app private directory, leaving zero plaintext keys or bearers on disk.

use serde::{Deserialize, Serialize};

use crate::vault::VaultError;

/// Key alias inside `AndroidKeyStore` holding the hardware/TEE AES-256-GCM wrap key.
pub const ANDROID_KEYSTORE_ALIAS: &str = "app.mobe.mobile.vault.master";

/// Ciphertext record persisted in `vault-sealed.json` without any plaintext secret.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SealedRecord {
    pub iv_hex: String,
    pub ciphertext_hex: String,
}

/// Encode raw bytes as lowercase hexadecimal text.
pub fn encode_hex(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for &byte in bytes {
        out.push(HEX[(byte >> 4) as usize] as char);
        out.push(HEX[(byte & 0x0f) as usize] as char);
    }
    out
}

/// Decode lowercase or uppercase hexadecimal text back into bytes.
pub fn decode_hex(raw: &str) -> Result<Vec<u8>, VaultError> {
    if !raw.len().is_multiple_of(2) {
        return Err(VaultError::Corrupted("odd hex length".into()));
    }
    let bytes = raw.as_bytes();
    let mut out = Vec::with_capacity(bytes.len() / 2);
    for chunk in bytes.chunks_exact(2) {
        let hi = nibble(chunk[0])?;
        let lo = nibble(chunk[1])?;
        out.push((hi << 4) | lo);
    }
    Ok(out)
}

fn nibble(byte: u8) -> Result<u8, VaultError> {
    match byte {
        b'0'..=b'9' => Ok(byte - b'0'),
        b'a'..=b'f' => Ok(byte - b'a' + 10),
        b'A'..=b'F' => Ok(byte - b'A' + 10),
        _ => Err(VaultError::Corrupted("invalid hex digit".into())),
    }
}

#[cfg(target_os = "android")]
mod android_impl {
    use std::collections::BTreeMap;
    use std::path::PathBuf;
    use std::sync::Mutex;

    use jni::objects::{JByteArray, JObject, JObjectArray, JValue};
    use jni::{JNIEnv, JavaVM};
    use mobe_client_core::{generate_master_private, AtomicJsonStore, StoreBackend};

    use crate::vault::{
        bearer_account_key, intro_account_key, SecretVault, VaultError, MASTER_KEY_ACCOUNT,
    };
    use crate::vault_android::{decode_hex, encode_hex, SealedRecord, ANDROID_KEYSTORE_ALIAS};

    const PURPOSE_ENCRYPT_AND_DECRYPT: i32 = 1 | 2;
    const CIPHER_ENCRYPT_MODE: i32 = 1;
    const CIPHER_DECRYPT_MODE: i32 = 2;
    const GCM_TAG_BITS: i32 = 128;

    /// AndroidKeyStore-backed vault storing only AES-256-GCM sealed ciphertexts on disk.
    pub struct AndroidKeystoreVault {
        store: Mutex<AtomicJsonStore>,
    }

    impl AndroidKeystoreVault {
        /// Create a sealed vault rooted in `app_data_dir/vault-sealed.json`.
        pub fn new(app_data_dir: PathBuf) -> Result<Self, VaultError> {
            let store = AtomicJsonStore::new(app_data_dir.join("vault-sealed.json"));
            Ok(Self {
                store: Mutex::new(store),
            })
        }

        fn load_map(&self) -> Result<BTreeMap<String, SealedRecord>, VaultError> {
            let guard = self
                .store
                .lock()
                .unwrap_or_else(|poisoned| poisoned.into_inner());
            match guard.load().map_err(|e| VaultError::Io(e.to_string()))? {
                Some(raw) => serde_json::from_value(raw)
                    .map_err(|e| VaultError::Corrupted(format!("sealed vault json: {e}"))),
                None => Ok(BTreeMap::new()),
            }
        }

        fn save_map(&self, map: &BTreeMap<String, SealedRecord>) -> Result<(), VaultError> {
            let guard = self
                .store
                .lock()
                .unwrap_or_else(|poisoned| poisoned.into_inner());
            let raw = serde_json::to_value(map)
                .map_err(|e| VaultError::Io(format!("serialize sealed vault: {e}")))?;
            guard.save(&raw).map_err(|e| VaultError::Io(e.to_string()))
        }

        fn with_jni<T>(
            f: impl FnOnce(&mut JNIEnv<'_>) -> Result<T, VaultError>,
        ) -> Result<T, VaultError> {
            let ctx = ndk_context::android_context();
            let vm_ptr = ctx.vm();
            if vm_ptr.is_null() {
                return Err(VaultError::Platform(
                    "Android JavaVM pointer is null".into(),
                ));
            }
            let vm = unsafe { JavaVM::from_raw(vm_ptr.cast()) }
                .map_err(|e| VaultError::Platform(format!("JavaVM::from_raw: {e}")))?;
            let mut env = vm
                .attach_current_thread()
                .map_err(|e| VaultError::Platform(format!("attach_current_thread: {e}")))?;
            let frame_result: Result<Result<T, VaultError>, jni::errors::Error> = env
                .with_local_frame(32, |env| {
                    let outcome = f(env);
                    if outcome.is_err() && env.exception_check().unwrap_or(false) {
                        let _ = env.exception_clear();
                    }
                    Ok(outcome)
                });
            match frame_result {
                Ok(outcome) => outcome,
                Err(err) => {
                    if env.exception_check().unwrap_or(false) {
                        let _ = env.exception_clear();
                    }
                    Err(VaultError::Platform(format!("with_local_frame: {err}")))
                }
            }
        }

        fn get_or_create_secret_key<'a>(env: &mut JNIEnv<'a>) -> Result<JObject<'a>, VaultError> {
            let ks_type = env
                .new_string("AndroidKeyStore")
                .map_err(|e| VaultError::Platform(e.to_string()))?;
            let ks = env
                .call_static_method(
                    "java/security/KeyStore",
                    "getInstance",
                    "(Ljava/lang/String;)Ljava/security/KeyStore;",
                    &[JValue::Object(&ks_type)],
                )
                .map_err(|e| VaultError::Platform(format!("KeyStore.getInstance: {e}")))?
                .l()
                .map_err(|e| VaultError::Platform(e.to_string()))?;
            env.call_method(
                &ks,
                "load",
                "(Ljava/security/KeyStore$LoadStoreParameter;)V",
                &[JValue::Object(&JObject::null())],
            )
            .map_err(|e| VaultError::Platform(format!("KeyStore.load: {e}")))?;

            let alias = env
                .new_string(ANDROID_KEYSTORE_ALIAS)
                .map_err(|e| VaultError::Platform(e.to_string()))?;
            let exists = env
                .call_method(
                    &ks,
                    "containsAlias",
                    "(Ljava/lang/String;)Z",
                    &[JValue::Object(&alias)],
                )
                .map_err(|e| VaultError::Platform(format!("KeyStore.containsAlias: {e}")))?
                .z()
                .map_err(|e| VaultError::Platform(e.to_string()))?;
            if exists {
                return env
                    .call_method(
                        &ks,
                        "getKey",
                        "(Ljava/lang/String;[C)Ljava/security/Key;",
                        &[JValue::Object(&alias), JValue::Object(&JObject::null())],
                    )
                    .map_err(|e| VaultError::Platform(format!("KeyStore.getKey: {e}")))?
                    .l()
                    .map_err(|e| VaultError::Platform(e.to_string()));
            }

            let alg = env
                .new_string("AES")
                .map_err(|e| VaultError::Platform(e.to_string()))?;
            let kg = env
                .call_static_method(
                    "javax/crypto/KeyGenerator",
                    "getInstance",
                    "(Ljava/lang/String;Ljava/lang/String;)Ljavax/crypto/KeyGenerator;",
                    &[JValue::Object(&alg), JValue::Object(&ks_type)],
                )
                .map_err(|e| VaultError::Platform(format!("KeyGenerator.getInstance: {e}")))?
                .l()
                .map_err(|e| VaultError::Platform(e.to_string()))?;

            let builder = env
                .new_object(
                    "android/security/keystore/KeyGenParameterSpec$Builder",
                    "(Ljava/lang/String;I)V",
                    &[
                        JValue::Object(&alias),
                        JValue::Int(PURPOSE_ENCRYPT_AND_DECRYPT),
                    ],
                )
                .map_err(|e| VaultError::Platform(format!("KeyGenParameterSpec.Builder: {e}")))?;

            let string_cls = env
                .find_class("java/lang/String")
                .map_err(|e| VaultError::Platform(e.to_string()))?;
            let gcm = env
                .new_string("GCM")
                .map_err(|e| VaultError::Platform(e.to_string()))?;
            let modes = env
                .new_object_array(1, &string_cls, &gcm)
                .map_err(|e| VaultError::Platform(e.to_string()))?;
            let builder = env
                .call_method(
                    &builder,
                    "setBlockModes",
                    "([Ljava/lang/String;)Landroid/security/keystore/KeyGenParameterSpec$Builder;",
                    &[JValue::Object(&JObject::from(modes))],
                )
                .map_err(|e| VaultError::Platform(e.to_string()))?
                .l()
                .map_err(|e| VaultError::Platform(e.to_string()))?;

            let no_pad = env
                .new_string("NoPadding")
                .map_err(|e| VaultError::Platform(e.to_string()))?;
            let paddings: JObjectArray<'_> = env
                .new_object_array(1, &string_cls, &no_pad)
                .map_err(|e| VaultError::Platform(e.to_string()))?;
            let builder = env
                .call_method(
                    &builder,
                    "setEncryptionPaddings",
                    "([Ljava/lang/String;)Landroid/security/keystore/KeyGenParameterSpec$Builder;",
                    &[JValue::Object(&JObject::from(paddings))],
                )
                .map_err(|e| VaultError::Platform(e.to_string()))?
                .l()
                .map_err(|e| VaultError::Platform(e.to_string()))?;

            let builder = env
                .call_method(
                    &builder,
                    "setKeySize",
                    "(I)Landroid/security/keystore/KeyGenParameterSpec$Builder;",
                    &[JValue::Int(256)],
                )
                .map_err(|e| VaultError::Platform(e.to_string()))?
                .l()
                .map_err(|e| VaultError::Platform(e.to_string()))?;

            let spec = env
                .call_method(
                    &builder,
                    "build",
                    "()Landroid/security/keystore/KeyGenParameterSpec;",
                    &[],
                )
                .map_err(|e| VaultError::Platform(e.to_string()))?
                .l()
                .map_err(|e| VaultError::Platform(e.to_string()))?;

            env.call_method(
                &kg,
                "init",
                "(Ljava/security/spec/AlgorithmParameterSpec;)V",
                &[JValue::Object(&spec)],
            )
            .map_err(|e| VaultError::Platform(format!("KeyGenerator.init: {e}")))?;

            env.call_method(&kg, "generateKey", "()Ljavax/crypto/SecretKey;", &[])
                .map_err(|e| VaultError::Platform(format!("KeyGenerator.generateKey: {e}")))?
                .l()
                .map_err(|e| VaultError::Platform(e.to_string()))
        }

        fn seal(plaintext: &[u8]) -> Result<SealedRecord, VaultError> {
            Self::with_jni(|env| {
                let key = Self::get_or_create_secret_key(env)?;
                let transform = env
                    .new_string("AES/GCM/NoPadding")
                    .map_err(|e| VaultError::Platform(e.to_string()))?;
                let cipher = env
                    .call_static_method(
                        "javax/crypto/Cipher",
                        "getInstance",
                        "(Ljava/lang/String;)Ljavax/crypto/Cipher;",
                        &[JValue::Object(&transform)],
                    )
                    .map_err(|e| VaultError::Platform(format!("Cipher.getInstance: {e}")))?
                    .l()
                    .map_err(|e| VaultError::Platform(e.to_string()))?;
                env.call_method(
                    &cipher,
                    "init",
                    "(ILjava/security/Key;)V",
                    &[JValue::Int(CIPHER_ENCRYPT_MODE), JValue::Object(&key)],
                )
                .map_err(|e| VaultError::Platform(format!("Cipher.init encrypt: {e}")))?;
                let input = env
                    .byte_array_from_slice(plaintext)
                    .map_err(|e| VaultError::Platform(e.to_string()))?;
                let ct_obj = env
                    .call_method(&cipher, "doFinal", "([B)[B", &[JValue::Object(&input)])
                    .map_err(|e| VaultError::Platform(format!("Cipher.doFinal encrypt: {e}")))?
                    .l()
                    .map_err(|e| VaultError::Platform(e.to_string()))?;
                let iv_obj = env
                    .call_method(&cipher, "getIV", "()[B", &[])
                    .map_err(|e| VaultError::Platform(format!("Cipher.getIV: {e}")))?
                    .l()
                    .map_err(|e| VaultError::Platform(e.to_string()))?;
                let iv = env
                    .convert_byte_array(JByteArray::from(iv_obj))
                    .map_err(|e| VaultError::Platform(e.to_string()))?;
                let ct = env
                    .convert_byte_array(JByteArray::from(ct_obj))
                    .map_err(|e| VaultError::Platform(e.to_string()))?;
                Ok(SealedRecord {
                    iv_hex: encode_hex(&iv),
                    ciphertext_hex: encode_hex(&ct),
                })
            })
        }

        fn unseal(record: &SealedRecord) -> Result<Vec<u8>, VaultError> {
            let iv = decode_hex(&record.iv_hex)?;
            let ct = decode_hex(&record.ciphertext_hex)?;
            Self::with_jni(|env| {
                let key = Self::get_or_create_secret_key(env)?;
                let transform = env
                    .new_string("AES/GCM/NoPadding")
                    .map_err(|e| VaultError::Platform(e.to_string()))?;
                let cipher = env
                    .call_static_method(
                        "javax/crypto/Cipher",
                        "getInstance",
                        "(Ljava/lang/String;)Ljavax/crypto/Cipher;",
                        &[JValue::Object(&transform)],
                    )
                    .map_err(|e| VaultError::Platform(format!("Cipher.getInstance: {e}")))?
                    .l()
                    .map_err(|e| VaultError::Platform(e.to_string()))?;
                let iv_arr = env
                    .byte_array_from_slice(&iv)
                    .map_err(|e| VaultError::Platform(e.to_string()))?;
                let gcm_spec = env
                    .new_object(
                        "javax/crypto/spec/GCMParameterSpec",
                        "(I[B)V",
                        &[JValue::Int(GCM_TAG_BITS), JValue::Object(&iv_arr)],
                    )
                    .map_err(|e| VaultError::Platform(format!("GCMParameterSpec: {e}")))?;
                env.call_method(
                    &cipher,
                    "init",
                    "(ILjava/security/Key;Ljava/security/spec/AlgorithmParameterSpec;)V",
                    &[
                        JValue::Int(CIPHER_DECRYPT_MODE),
                        JValue::Object(&key),
                        JValue::Object(&gcm_spec),
                    ],
                )
                .map_err(|e| VaultError::Platform(format!("Cipher.init decrypt: {e}")))?;
                let ct_arr = env
                    .byte_array_from_slice(&ct)
                    .map_err(|e| VaultError::Platform(e.to_string()))?;
                let pt_obj = env
                    .call_method(&cipher, "doFinal", "([B)[B", &[JValue::Object(&ct_arr)])
                    .map_err(|e| VaultError::Corrupted(format!("Cipher.doFinal decrypt: {e}")))?
                    .l()
                    .map_err(|e| VaultError::Platform(e.to_string()))?;
                env.convert_byte_array(JByteArray::from(pt_obj))
                    .map_err(|e| VaultError::Platform(e.to_string()))
            })
        }

        fn load_bytes(&self, account: &str) -> Result<Option<Vec<u8>>, VaultError> {
            let map = self.load_map()?;
            match map.get(account) {
                Some(record) => Self::unseal(record).map(Some),
                None => Ok(None),
            }
        }

        fn store_bytes(&self, account: &str, value: &[u8]) -> Result<(), VaultError> {
            let mut map = self.load_map()?;
            let sealed = Self::seal(value)?;
            map.insert(account.to_string(), sealed);
            self.save_map(&map)
        }

        fn delete_account(&self, account: &str) -> Result<(), VaultError> {
            let mut map = self.load_map()?;
            if map.remove(account).is_some() {
                self.save_map(&map)?;
            }
            Ok(())
        }

        fn load_utf8(&self, account: &str) -> Result<Option<String>, VaultError> {
            match self.load_bytes(account)? {
                Some(bytes) => String::from_utf8(bytes)
                    .map(Some)
                    .map_err(|_| VaultError::Corrupted(format!("non-utf8 secret {account}"))),
                None => Ok(None),
            }
        }
    }

    impl SecretVault for AndroidKeystoreVault {
        fn get_or_create_master_key(&self) -> Result<[u8; 32], VaultError> {
            if let Some(raw) = self.load_bytes(MASTER_KEY_ACCOUNT)? {
                let key: [u8; 32] = raw
                    .as_slice()
                    .try_into()
                    .map_err(|_| VaultError::Corrupted("invalid master key length".into()))?;
                return Ok(key);
            }
            let key =
                generate_master_private().map_err(|err| VaultError::Platform(err.to_string()))?;
            self.store_bytes(MASTER_KEY_ACCOUNT, &key)?;
            Ok(key)
        }

        fn load_bearer(&self, target_host: &str) -> Result<Option<String>, VaultError> {
            self.load_utf8(&bearer_account_key(target_host))
        }

        fn store_bearer(&self, target_host: &str, bearer: &str) -> Result<(), VaultError> {
            self.store_bytes(&bearer_account_key(target_host), bearer.as_bytes())
        }

        fn delete_bearer(&self, target_host: &str) -> Result<(), VaultError> {
            self.delete_account(&bearer_account_key(target_host))
        }

        fn load_intro_address(&self, target_host: &str) -> Result<Option<String>, VaultError> {
            self.load_utf8(&intro_account_key(target_host))
        }

        fn store_intro_address(&self, target_host: &str, address: &str) -> Result<(), VaultError> {
            self.store_bytes(&intro_account_key(target_host), address.as_bytes())
        }

        fn delete_intro_address(&self, target_host: &str) -> Result<(), VaultError> {
            self.delete_account(&intro_account_key(target_host))
        }
    }
}

#[cfg(target_os = "android")]
pub use android_impl::AndroidKeystoreVault;
