// What the Mac's own Now Playing shows (Control Center's player): any app
// or browser tab that plays, read and moved through the system's media
// framework. Built by system_playing.py into a small library and run inside
// /usr/bin/perl, which macOS lets use that framework (an app may not since
// macOS 15.4). Idea from github.com/ungive/mediaremote-adapter (BSD 3-Clause).
//
// Two entry points, each run once by perl and each printing one line:
//   flash_playing_get   {"title", "artist", ...} or null
//   flash_playing_send  FLASH_PLAYING_DO: play, pause, toggle, stop, next,
//                       previous, or seek with FLASH_PLAYING_AT (seconds)

#import <AppKit/AppKit.h>
#import <Foundation/Foundation.h>
#include <dispatch/dispatch.h>
#include <libproc.h>
#include <stdio.h>

typedef void (*GetInfo)(dispatch_queue_t, void (^)(NSDictionary *));
typedef void (*GetPID)(dispatch_queue_t, void (^)(int));
typedef void (*GetPlaying)(dispatch_queue_t, void (^)(bool));
typedef void (*GetClient)(dispatch_queue_t, void (^)(id));
typedef bool (*SendCommand)(int, id);
typedef void (*SetElapsed)(double);

static CFBundleRef framework(void) {
    static CFBundleRef bundle = NULL;
    if (bundle == NULL) {
        NSURL *url = [NSURL fileURLWithPath:
            @"/System/Library/PrivateFrameworks/MediaRemote.framework"];
        bundle = CFBundleCreate(kCFAllocatorDefault, (__bridge CFURLRef)url);
    }
    return bundle;
}

static void *symbol(NSString *name) {
    CFBundleRef bundle = framework();
    return bundle ? CFBundleGetFunctionPointerForName(
        bundle, (__bridge CFStringRef)name) : NULL;
}

static void say(id value) {
    NSData *data = value ? [NSJSONSerialization dataWithJSONObject:value
                                                           options:0
                                                             error:nil]
                         : nil;
    if (data) {
        fwrite(data.bytes, 1, data.length, stdout);
    } else {
        fputs("null", stdout);
    }
    fputs("\n", stdout);
    fflush(stdout);
}

static void fail(NSString *why) {
    say(@{@"error" : why});
}

static NSString *appName(NSString *bundleID) {
    if (bundleID.length == 0) return @"";
    NSURL *app = [[NSWorkspace sharedWorkspace]
        URLForApplicationWithBundleIdentifier:bundleID];
    if (app == nil) return @"";
    NSString *name = [[NSFileManager defaultManager] displayNameAtPath:app.path];
    return [name hasSuffix:@".app"] ? [name substringToIndex:name.length - 4]
                                    : (name ?: @"");
}

static id plain(id value) {
    // What JSON can hold: numbers, words, true or false.
    if ([value isKindOfClass:[NSString class]] ||
        [value isKindOfClass:[NSNumber class]]) {
        return value;
    }
    return nil;
}

void flash_playing_get(void) {
    GetInfo getInfo = symbol(@"MRMediaRemoteGetNowPlayingInfo");
    GetPID getPID = symbol(@"MRMediaRemoteGetNowPlayingApplicationPID");
    GetPlaying getPlaying =
        symbol(@"MRMediaRemoteGetNowPlayingApplicationIsPlaying");
    GetClient getClient = symbol(@"MRMediaRemoteGetNowPlayingClient");
    if (!getInfo || !getPID || !getPlaying) {
        fail(@"This Mac's media framework has changed.");
        return;
    }
    dispatch_queue_t queue =
        dispatch_queue_create("flash.playing", DISPATCH_QUEUE_SERIAL);
    dispatch_group_t group = dispatch_group_create();
    __block NSDictionary *info = nil;
    __block int pid = 0;
    __block bool playing = false;
    __block NSString *parent = nil;
    __block NSString *own = nil;

    dispatch_group_enter(group);
    getInfo(queue, ^(NSDictionary *found) {
      info = [found copy];
      dispatch_group_leave(group);
    });
    dispatch_group_enter(group);
    getPID(queue, ^(int found) {
      pid = found;
      dispatch_group_leave(group);
    });
    dispatch_group_enter(group);
    getPlaying(queue, ^(bool found) {
      playing = found;
      dispatch_group_leave(group);
    });
    if (getClient) {
        dispatch_group_enter(group);
        getClient(queue, ^(id client) {
          if (client && [client respondsToSelector:@selector(
                            parentApplicationBundleIdentifier)]) {
              parent = [client valueForKey:@"parentApplicationBundleIdentifier"];
          }
          if (client && [client respondsToSelector:@selector(bundleIdentifier)]) {
              own = [client valueForKey:@"bundleIdentifier"];
          }
          dispatch_group_leave(group);
        });
    }
    if (dispatch_group_wait(group, dispatch_time(DISPATCH_TIME_NOW,
                                                 2 * NSEC_PER_SEC)) != 0) {
        fail(@"The Mac's Now Playing didn't answer in time.");
        return;
    }
    NSString *title = plain(info[@"kMRMediaRemoteNowPlayingInfoTitle"]);
    if (title.length == 0) {
        say(nil);
        return;
    }
    NSMutableDictionary *out = [NSMutableDictionary dictionary];
    out[@"title"] = title;
    for (NSString *key in @[ @"Artist", @"Album" ]) {
        id value = plain(info[[@"kMRMediaRemoteNowPlayingInfo"
            stringByAppendingString:key]]);
        if (value) out[key.lowercaseString] = value;
    }
    NSNumber *duration = plain(info[@"kMRMediaRemoteNowPlayingInfoDuration"]);
    NSNumber *elapsed = plain(info[@"kMRMediaRemoteNowPlayingInfoElapsedTime"]);
    NSNumber *rate = plain(info[@"kMRMediaRemoteNowPlayingInfoPlaybackRate"]);
    id stamp = info[@"kMRMediaRemoteNowPlayingInfoTimestamp"];
    double position = elapsed.doubleValue;
    if (playing && [stamp isKindOfClass:[NSDate class]]) {
        // Where it is now: where it was at that moment, moved on since.
        double speed = rate ? rate.doubleValue : 1.0;
        position += [[NSDate date] timeIntervalSinceDate:stamp] * speed;
    }
    if (duration.doubleValue > 0) {
        out[@"duration"] = duration;
        position = MIN(position, duration.doubleValue);
    }
    out[@"position"] = @(MAX(0, position));
    out[@"playing"] = @(playing);
    out[@"pid"] = @(pid);
    char path[PROC_PIDPATHINFO_MAXSIZE] = {0};
    if (pid > 0 && proc_pidpath(pid, path, sizeof(path)) > 0) {
        out[@"path"] = @(path);
    }
    NSString *bundle = [NSRunningApplication
        runningApplicationWithProcessIdentifier:pid].bundleIdentifier;
    // A browser's tab plays through the browser's media helper: the browser
    // is the parent, and its name is the one people know.
    NSString *named = parent.length ? parent : (bundle.length ? bundle : own);
    if (named.length) out[@"bundle"] = named;
    NSString *app = appName(named);
    if (app.length) out[@"app"] = app;
    say(out);
}

void flash_playing_send(void) {
    NSDictionary *env = [[NSProcessInfo processInfo] environment];
    NSString *what = env[@"FLASH_PLAYING_DO"] ?: @"";
    if ([what isEqualToString:@"seek"]) {
        SetElapsed setElapsed = symbol(@"MRMediaRemoteSetElapsedTime");
        if (!setElapsed) {
            fail(@"This Mac's media framework can't seek.");
            return;
        }
        setElapsed([env[@"FLASH_PLAYING_AT"] doubleValue]);
        say(@{@"ok" : @YES});
        return;
    }
    NSDictionary *commands = @{
        @"play" : @0, @"pause" : @1, @"toggle" : @2, @"stop" : @3,
        @"next" : @4, @"previous" : @5
    };
    NSNumber *command = commands[what];
    SendCommand send = symbol(@"MRMediaRemoteSendCommand");
    if (command == nil || !send) {
        fail([NSString stringWithFormat:@"Can't %@ that.", what]);
        return;
    }
    say(@{@"ok" : @(send(command.intValue, nil))});
}
