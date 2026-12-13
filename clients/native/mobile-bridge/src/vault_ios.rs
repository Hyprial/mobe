//! Apple iOS Keychain Services (`Security.framework`) `SecretVault` implementation.
//!
//! Decisions (W4b `feat/tauri-mobile-shell`, 2026-12-07):
//! - Uses `kSecClassGenericPassword` with service `"app.mobe.mobile.vault"` and
//!   `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly` so keys never leave the
//!   device in backups and remain locked until first unlock after reboot.
//! - Calls `SecItemCopyMatching`, `SecItemAdd`, `SecItemUpdate`, and
//!   `SecItemDelete` directly via C FFI with RAII `CFRelease` wrappers.

/// Keychain `kSecAttrService` identifier used for all iOS mobile vault entries.
pub const IOS_KEYCHAIN_SERVICE: &str = "app.mobe.mobile.vault";

#[cfg(target_os = "ios")]
mod ios_impl {
    use std::ffi::c_void;
    use std::ptr;
    use std::slice;

    use mobe_client_core::generate_master_private;

    use crate::vault::{
        bearer_account_key, intro_account_key, SecretVault, VaultError, MASTER_KEY_ACCOUNT,
    };
    use crate::vault_ios::IOS_KEYCHAIN_SERVICE;

    type CFTypeRef = *const c_void;
    type CFAllocatorRef = *const c_void;
    type CFStringRef = *const c_void;
    type CFDataRef = *const c_void;
    type CFDictionaryRef = *const c_void;
    type CFMutableDictionaryRef = *mut c_void;
    type CFBooleanRef = *const c_void;
    type CFIndex = isize;
    type OSStatus = i32;

    const K_CF_STRING_ENCODING_UTF8: u32 = 0x0800_0100;
    const ERR_SEC_SUCCESS: OSStatus = 0;
    const ERR_SEC_DUPLICATE_ITEM: OSStatus = -25299;
    const ERR_SEC_ITEM_NOT_FOUND: OSStatus = -25300;

    #[link(name = "CoreFoundation", kind = "framework")]
    extern "C" {
        static kCFAllocatorDefault: CFAllocatorRef;
        static kCFBooleanTrue: CFBooleanRef;
        static kCFTypeDictionaryKeyCallBacks: c_void;
        static kCFTypeDictionaryValueCallBacks: c_void;

        fn CFRelease(cf: CFTypeRef);
        fn CFStringCreateWithBytes(
            alloc: CFAllocatorRef,
            bytes: *const u8,
            num_bytes: CFIndex,
            encoding: u32,
            is_external_representation: u8,
        ) -> CFStringRef;
        fn CFDataCreate(alloc: CFAllocatorRef, bytes: *const u8, length: CFIndex) -> CFDataRef;
        fn CFDataGetLength(the_data: CFDataRef) -> CFIndex;
        fn CFDataGetBytePtr(the_data: CFDataRef) -> *const u8;
        fn CFDictionaryCreateMutable(
            allocator: CFAllocatorRef,
            capacity: CFIndex,
            key_callbacks: *const c_void,
            value_callbacks: *const c_void,
        ) -> CFMutableDictionaryRef;
        fn CFDictionarySetValue(the_dict: CFMutableDictionaryRef, key: CFTypeRef, value: CFTypeRef);
    }

    #[link(name = "Security", kind = "framework")]
    extern "C" {
        static kSecClass: CFStringRef;
        static kSecClassGenericPassword: CFStringRef;
        static kSecAttrService: CFStringRef;
        static kSecAttrAccount: CFStringRef;
        static kSecAttrAccessible: CFStringRef;
        static kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly: CFStringRef;
        static kSecValueData: CFStringRef;
        static kSecReturnData: CFStringRef;
        static kSecMatchLimit: CFStringRef;
        static kSecMatchLimitOne: CFStringRef;

        fn SecItemCopyMatching(query: CFDictionaryRef, result: *mut CFTypeRef) -> OSStatus;
        fn SecItemAdd(attributes: CFDictionaryRef, result: *mut CFTypeRef) -> OSStatus;
        fn SecItemUpdate(query: CFDictionaryRef, attributes_to_update: CFDictionaryRef)
            -> OSStatus;
        fn SecItemDelete(query: CFDictionaryRef) -> OSStatus;
    }

    struct CfOwned(CFTypeRef);

    impl CfOwned {
        fn new(ptr: CFTypeRef) -> Result<Self, VaultError> {
            if ptr.is_null() {
                return Err(VaultError::Platform(
                    "CoreFoundation allocation returned null".into(),
                ));
            }
            Ok(Self(ptr))
        }

        fn as_ptr(&self) -> CFTypeRef {
            self.0
        }
    }

    impl Drop for CfOwned {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe { CFRelease(self.0) };
            }
        }
    }

    fn cf_string(text: &str) -> Result<CfOwned, VaultError> {
        let raw = unsafe {
            CFStringCreateWithBytes(
                kCFAllocatorDefault,
                text.as_ptr(),
                text.len() as CFIndex,
                K_CF_STRING_ENCODING_UTF8,
                0,
            )
        };
        CfOwned::new(raw)
    }

    fn cf_data(bytes: &[u8]) -> Result<CfOwned, VaultError> {
        let raw =
            unsafe { CFDataCreate(kCFAllocatorDefault, bytes.as_ptr(), bytes.len() as CFIndex) };
        CfOwned::new(raw)
    }

    fn new_mutable_dict() -> Result<CfOwned, VaultError> {
        let raw = unsafe {
            CFDictionaryCreateMutable(
                kCFAllocatorDefault,
                0,
                &kCFTypeDictionaryKeyCallBacks as *const c_void,
                &kCFTypeDictionaryValueCallBacks as *const c_void,
            )
        };
        CfOwned::new(raw as CFTypeRef)
    }

    fn base_query(account: &str) -> Result<CfOwned, VaultError> {
        let dict = new_mutable_dict()?;
        let service = cf_string(IOS_KEYCHAIN_SERVICE)?;
        let acct = cf_string(account)?;
        unsafe {
            let m = dict.as_ptr() as CFMutableDictionaryRef;
            CFDictionarySetValue(m, kSecClass, kSecClassGenericPassword);
            CFDictionarySetValue(m, kSecAttrService, service.as_ptr());
            CFDictionarySetValue(m, kSecAttrAccount, acct.as_ptr());
        }
        Ok(dict)
    }

    /// iOS Keychain-backed `SecretVault`.
    #[derive(Debug, Default)]
    pub struct IosKeychainVault;

    impl IosKeychainVault {
        /// Create a new handle to the iOS Keychain service namespace.
        pub fn new() -> Self {
            Self
        }

        fn load_bytes(&self, account: &str) -> Result<Option<Vec<u8>>, VaultError> {
            let query = base_query(account)?;
            unsafe {
                let m = query.as_ptr() as CFMutableDictionaryRef;
                CFDictionarySetValue(m, kSecReturnData, kCFBooleanTrue);
                CFDictionarySetValue(m, kSecMatchLimit, kSecMatchLimitOne);
            }
            let mut result: CFTypeRef = ptr::null();
            let status = unsafe { SecItemCopyMatching(query.as_ptr(), &mut result) };
            if status == ERR_SEC_ITEM_NOT_FOUND {
                return Ok(None);
            }
            if status != ERR_SEC_SUCCESS {
                return Err(VaultError::Platform(format!(
                    "SecItemCopyMatching failed with OSStatus {status}"
                )));
            }
            let owned = CfOwned::new(result)?;
            let length = unsafe { CFDataGetLength(owned.as_ptr()) };
            if length < 0 {
                return Err(VaultError::Corrupted("negative CFData length".into()));
            }
            let data_ptr = unsafe { CFDataGetBytePtr(owned.as_ptr()) };
            if data_ptr.is_null() && length > 0 {
                return Err(VaultError::Corrupted("null CFData byte pointer".into()));
            }
            let bytes = if length == 0 {
                Vec::new()
            } else {
                unsafe { slice::from_raw_parts(data_ptr, length as usize) }.to_vec()
            };
            Ok(Some(bytes))
        }

        fn store_bytes(&self, account: &str, value: &[u8]) -> Result<(), VaultError> {
            let add_attrs = base_query(account)?;
            let data = cf_data(value)?;
            unsafe {
                let m = add_attrs.as_ptr() as CFMutableDictionaryRef;
                CFDictionarySetValue(
                    m,
                    kSecAttrAccessible,
                    kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
                );
                CFDictionarySetValue(m, kSecValueData, data.as_ptr());
            }
            let status = unsafe { SecItemAdd(add_attrs.as_ptr(), ptr::null_mut()) };
            if status == ERR_SEC_SUCCESS {
                return Ok(());
            }
            if status != ERR_SEC_DUPLICATE_ITEM {
                return Err(VaultError::Platform(format!(
                    "SecItemAdd failed with OSStatus {status}"
                )));
            }
            let query = base_query(account)?;
            let update_attrs = new_mutable_dict()?;
            unsafe {
                let m = update_attrs.as_ptr() as CFMutableDictionaryRef;
                CFDictionarySetValue(m, kSecValueData, data.as_ptr());
                CFDictionarySetValue(
                    m,
                    kSecAttrAccessible,
                    kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
                );
            }
            let update_status = unsafe { SecItemUpdate(query.as_ptr(), update_attrs.as_ptr()) };
            if update_status == ERR_SEC_SUCCESS {
                Ok(())
            } else {
                Err(VaultError::Platform(format!(
                    "SecItemUpdate failed with OSStatus {update_status}"
                )))
            }
        }

        fn delete_account(&self, account: &str) -> Result<(), VaultError> {
            let query = base_query(account)?;
            let status = unsafe { SecItemDelete(query.as_ptr()) };
            if status == ERR_SEC_SUCCESS || status == ERR_SEC_ITEM_NOT_FOUND {
                Ok(())
            } else {
                Err(VaultError::Platform(format!(
                    "SecItemDelete failed with OSStatus {status}"
                )))
            }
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

    impl SecretVault for IosKeychainVault {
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

#[cfg(target_os = "ios")]
pub use ios_impl::IosKeychainVault;
