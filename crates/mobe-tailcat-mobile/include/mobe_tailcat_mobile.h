/*
Stable WP5 C ABI shared with the Rust declarations. Handles are never reused;
all calls synchronously copy or borrow caller memory only until they return.
No native error strings, private keys or secret addresses appear in results.
*/
#ifndef MOBE_TAILCAT_MOBILE_H
#define MOBE_TAILCAT_MOBILE_H

#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum MobeTailcatCode {
    MOBE_TAILCAT_OK = 0,
    MOBE_TAILCAT_INVALID_ARGUMENT = 1,
    MOBE_TAILCAT_INVALID_HANDLE = 2,
    MOBE_TAILCAT_CLOSED = 3,
    MOBE_TAILCAT_TIMEOUT = 4,
    MOBE_TAILCAT_EOF = 5,
    MOBE_TAILCAT_TRANSPORT = 6,
    MOBE_TAILCAT_KEY_MISMATCH = 7,
    MOBE_TAILCAT_BUSY = 8,
    MOBE_TAILCAT_UNSUPPORTED = 9,
    MOBE_TAILCAT_BUFFER_TOO_SMALL = 10
} MobeTailcatCode;

int MobeTailcatSetInterfaces(char *platform_snapshot_json);
int MobeTailcatDiagnosticPing(unsigned long long client, unsigned int timeout_ms);
int MobeTailcatDiagnosticRecord(char *path, char *stage);
int MobeTailcatOpen(
    char *address,
    char *client_private,
    char *expected_server_public,
    int force_derp,
    unsigned int timeout_ms,
    unsigned long long *out_client);
int MobeTailcatServerPublic(
    unsigned long long client,
    unsigned char *buffer,
    size_t capacity,
    size_t *out_length);
int MobeTailcatDial(
    unsigned long long client,
    unsigned int port,
    unsigned int timeout_ms,
    unsigned long long *out_stream);
int MobeTailcatRead(
    unsigned long long stream,
    unsigned char *buffer,
    size_t capacity,
    unsigned int timeout_ms,
    size_t *out_read);
int MobeTailcatWrite(
    unsigned long long stream,
    unsigned char *data,
    size_t length,
    unsigned int timeout_ms,
    size_t *out_written);
int MobeTailcatCloseWrite(unsigned long long stream);
int MobeTailcatCloseStream(unsigned long long stream);
int MobeTailcatCloseClient(unsigned long long client);

#ifdef __cplusplus
}
#endif
#endif
