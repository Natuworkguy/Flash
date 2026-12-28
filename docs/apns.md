# Remote notifications and Live Activity updates (optional)

Flash can send a small, private-by-design APNs update from your own running
computer to your paired iPhone. This works when the phone app is suspended;
it does not depend on background audio or background polling. Apple decides
when to deliver a push. Flash never promises instant or guaranteed delivery.

This first version sends only generic approval-needed and turn-ended alerts,
and updates already started Live Activities. The payload can include a count
of agents and a generic stage, never chat text, prompts, arguments, file
names, titles, answers, or model output. Tap to open the exact account and
chat; review approvals in Flash. Personal owner-paired devices and the
owner's non-shared, non-incognito chats only. Shared devices, member
sessions, and private guest conversations cannot subscribe. The app's
existing local notifications and activities continue without APNs.

## Developer configuration

Start with [Apple's instructions for token-based APNs](https://developer.apple.com/documentation/usernotifications/establishing-a-token-based-connection-to-apns),
[the ActivityKit push documentation](https://developer.apple.com/documentation/activitykit/starting-and-updating-live-activities-with-activitykit-push-notifications),
and your Apple Developer account. This is an optional paid-distribution
capability, not available with the default free-signing build. Enable Push
Notifications for your app bundle ID and create a suitable APNs signing key;
use the sandbox for development builds and production for distribution.
Use the same app bundle ID and environment on the host and iOS build.

Only on the computer running Flash, create a private folder:

```sh
mkdir -m 700 ~/.flash/apns
```

Place the Apple signing key there as `auth.p8` and a local `config.json`
with these fields (replace every placeholder):

```json
{
  "enabled": true,
  "environment": "sandbox",
  "bundle_id": "com.yourname.flash",
  "team_id": "YOURTEAMID",
  "key_id": "YOURKEYID"
}
```

Set both file permissions to 600 and keep the directory owner-only.
Never upload the signing key to Git, to Flash chats or to a shared device.
Flash's automatic backups exclude this folder, including device tokens.
The host must have its `httpx[http2]` and `cryptography` dependencies and
access to Apple's APNs endpoints over TLS. The provider JWT is signed with
ES256 and cached for 45 minutes; a changed key/account/topic creates a new
connection. The host cannot be configured from a remote API.

On iPhone, build the optional APNs entitlement described by flash-ios's
Signing.xcconfig, pair to your computer, then turn on Settings → Notifications
→ Remote updates. The setting shows whether the host is configured and
registered, not whether a push has been physically delivered. Local alerts
remain available. Activities created after the toggle are eligible for APNs
updates; a new Live Activity is not remotely started.

## Operational boundaries

Turn off Remote updates to unregister from known reachable computers.
If a computer is unavailable, its last registration expires after 24 hours;
turn it off on that computer immediately by changing `enabled` to false.
Sign-out/revoking a device invalidates its route before each subsequent
send. A notification already in transit may still be delivered and contains
only generic status; a stale account cannot open the chat. A force-quit,
network loss, Apple's delivery budget, and an unavailable Flash host may
prevent or delay updates. Flash does not try to bypass iOS background limits.

Tests exercise the actual local API, account/device revocation, private-file
rules, payload shape and signature generation through a fake APNs transport.
End-to-end delivery requires your correctly signed physical device and
private Apple key. No Apple request or credentials are used in the tests.
