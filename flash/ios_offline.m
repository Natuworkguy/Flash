// Put into an app started in a simulator, so it runs as it would with
// no network: every http and https request it makes through the system's
// own URL loading (URLSession, AsyncImage and what is built on them)
// fails at once as "not connected to the internet". The Mac's own
// network, and every other app, is left alone. A web view and raw
// sockets are not covered. See ioscheck.py.

#import <Foundation/Foundation.h>
#import <objc/runtime.h>

@interface FlashOffline : NSURLProtocol
@end

@implementation FlashOffline

+ (BOOL)canInitWithRequest:(NSURLRequest *)request {
    NSString *scheme = request.URL.scheme.lowercaseString;
    return [scheme isEqualToString:@"http"]
        || [scheme isEqualToString:@"https"];
}

+ (NSURLRequest *)canonicalRequestForRequest:(NSURLRequest *)request {
    return request;
}

- (void)startLoading {
    NSMutableDictionary *info = [NSMutableDictionary dictionary];
    info[NSLocalizedDescriptionKey] =
        @"The Internet connection appears to be offline.";
    if (self.request.URL) {
        info[NSURLErrorFailingURLErrorKey] = self.request.URL;
    }
    [self.client URLProtocol:self
            didFailWithError:[NSError
                errorWithDomain:NSURLErrorDomain
                           code:NSURLErrorNotConnectedToInternet
                       userInfo:info]];
}

- (void)stopLoading {
}

@end

static NSArray<Class> *(*theirs)(id, SEL);

static NSArray<Class> *oursFirst(id self, SEL command) {
    NSArray<Class> *had = theirs(self, command) ?: @[];
    if ([had containsObject:FlashOffline.class]) { return had; }
    return [@[ FlashOffline.class ] arrayByAddingObjectsFromArray:had];
}

__attribute__((constructor)) static void start(void) {
    @autoreleasepool {
        [NSURLProtocol registerClass:FlashOffline.class];
        Class kind = object_getClass(
            [NSURLSessionConfiguration defaultSessionConfiguration]);
        Method asked = class_getInstanceMethod(
            kind, @selector(protocolClasses));
        if (asked) {
            theirs = (NSArray<Class> *(*)(id, SEL))
                method_setImplementation(asked, (IMP)oursFirst);
        }
        // Said, so Flash never reports a try without a network that had one.
        NSString *mark = NSProcessInfo.processInfo
                             .environment[@"FLASH_OFFLINE_MARK"];
        if (mark) {
            [@"on" writeToFile:mark
                    atomically:YES
                      encoding:NSUTF8StringEncoding
                         error:nil];
        }
    }
}
