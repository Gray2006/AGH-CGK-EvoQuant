package io.github.gray2006.evoquant.mobile;

import android.app.Activity;
import android.content.Intent;
import android.content.ActivityNotFoundException;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.view.WindowInsets;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.util.Collections;

/** Local-only thin wrapper. No network permission, account or JS native bridge. */
public final class MainActivity extends Activity {
    private static final String HOST = "appassets.androidplatform.net";
    private static final String START = "https://" + HOST + "/index.html";
    private static final int PICK = 801;
    private static final int BACKGROUND = Color.rgb(11, 16, 25);
    private WebView web;
    private ValueCallback<Uri[]> pending;

    private static boolean local(Uri u) {
        return "https".equals(u.getScheme()) && HOST.equals(u.getHost())
            && u.getPort() == -1 && u.getUserInfo() == null && u.getQuery() == null;
    }

    private WebResourceResponse intercept(Uri uri) {
        if (local(uri)) {
            String path = uri.getPath();
            if (path == null) return forbidden();
            String mime;
            switch (path) {
                case "/index.html": mime = "text/html"; break;
                case "/style.css": mime = "text/css"; break;
                case "/app.js": mime = "application/javascript"; break;
                case "/manifest.webmanifest": mime = "application/manifest+json"; break;
                case "/icon-192.png":
                case "/icon-512.png": mime = "image/png"; break;
                default: return forbidden();
            }
            try {
                return new WebResourceResponse(mime, mime.equals("image/png") ? null : "UTF-8",
                    getAssets().open(path.substring(1)));
            } catch (IOException ignored) {
                return forbidden();
            }
        }
        // The user explicitly grants a read URI via Android's Storage Access
        // Framework. Never navigate to it; WebView consumes it as a file input.
        return forbidden();
    }

    private static WebResourceResponse forbidden() {
        return new WebResourceResponse("text/plain", "UTF-8", 403, "Forbidden",
            Collections.emptyMap(), new ByteArrayInputStream(new byte[0]));
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        if (Build.VERSION.SDK_INT < 35) {
            getWindow().setStatusBarColor(BACKGROUND);
            getWindow().setNavigationBarColor(BACKGROUND);
        }
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(BACKGROUND);
        if (Build.VERSION.SDK_INT >= 35) {
            root.setOnApplyWindowInsetsListener((view, insets) -> {
                android.graphics.Insets bars = insets.getInsets(
                    WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                view.setPadding(bars.left, bars.top, bars.right, bars.bottom);
                return insets;
            });
        }
        web = new WebView(this);
        web.setBackgroundColor(BACKGROUND);
        root.addView(web, new FrameLayout.LayoutParams(-1, -1));
        setContentView(root);
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setAllowFileAccess(false);
        // Required for the specific content URI selected through the file chooser.
        settings.setAllowContentAccess(true);
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setAllowUniversalAccessFromFileURLs(false);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        settings.setSupportMultipleWindows(false);
        settings.setDomStorageEnabled(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setMediaPlaybackRequiresUserGesture(true);
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest req) {
                return true; // no arbitrary navigation, even within appassets
            }
            @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest req) {
                if (!"GET".equals(req.getMethod())) return forbidden();
                return intercept(req.getUrl());
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                                       FileChooserParams params) {
                if (pending != null) pending.onReceiveValue(null);
                pending = callback;
                Intent choose = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                choose.addCategory(Intent.CATEGORY_OPENABLE);
                choose.setType("application/json");
                choose.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                try {
                    startActivityForResult(choose, PICK);
                } catch (ActivityNotFoundException ignored) {
                    pending.onReceiveValue(null);
                    pending = null;
                }
                return true;
            }
        });
        web.loadUrl(START);
    }

    @Override protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != PICK || pending == null) return;
        Uri uri = resultCode == RESULT_OK && data != null ? data.getData() : null;
        pending.onReceiveValue(uri != null && "content".equals(uri.getScheme()) ? new Uri[]{uri} : null);
        pending = null;
    }

    @Override protected void onDestroy() {
        if (pending != null) {
            pending.onReceiveValue(null);
            pending = null;
        }
        if (web != null) web.destroy();
        super.onDestroy();
    }
}
