# Giám sát và xử lý bưu kiện trên điện thoại

Thư mục này gồm dự án [Android](android), [iOS](ios/App) dùng Capacitor 8 và [bản web](public) chạy bằng Safari hoặc Chrome. Máy tính của trạm chạy FastAPI, đọc camera, lưu lịch sử và giữ kết nối duy nhất tới ESP32. Máy tính và điện thoại dùng chung tài khoản và quyền truy cập. Chỉ chủ quản và quản lý có thể mở trang Vận hành.

## Cài bản Release lên điện thoại Android bằng QR

Bản [Trạm phân loại Release](../output/TramPhanLoai-release.apk) dùng Android 8.0 trở lên và có mã ứng dụng riêng `vn.httm.phanloai.station`. Bản này chỉ tin CA của trạm đã đóng gói khi gọi HTTPS. Điện thoại không cần cài CA vào hệ thống. Bản debug, máy ảo, trình duyệt và iOS vẫn dùng cấu hình riêng ở các mục dưới.

1. Cho máy tính và điện thoại vào cùng Wi-Fi riêng đáng tin cậy. Chạy [chay_mobile.bat](../chay_mobile.bat) một lần. Nếu đang dùng chế độ này, giữ nguyên. Nếu chỉ đang chạy web cục bộ, dừng trạm khi an toàn rồi chuyển sang chế độ điện thoại.
2. Chạy [chia_se_apk.bat](../chia_se_apk.bat) trên máy tính. Giữ cửa sổ lệnh mở. [Trang hai mã QR](../output/TramPhanLoai-QR.html) mở trên máy tính sau khi xác minh chứng chỉ và phiên bản dịch vụ trạm.
3. Dùng camera điện thoại quét mã **Tải ứng dụng**. Chọn **Tải APK Android**. Đối chiếu SHA-256 của tệp đã tải với giá trị trên máy tính, mở APK và làm theo trình cài đặt Android. Nếu trình duyệt chặn tải HTTP hoặc bạn không thể đối chiếu tệp, chuyển trực tiếp APK từ máy trạm qua USB.
4. Mở ứng dụng vừa cài, chọn **Quét mã QR của trạm** và quét mã **Kết nối trạm**. Đối chiếu IP rồi chọn **Kết nối** và đăng nhập. Chỉ nhập tài khoản trong ứng dụng hoặc trang HTTPS của trạm.
5. Bấm Ctrl+C ở cửa sổ chia sẻ để dừng sớm. Trang tải tự đóng sau 30 phút. App vẫn kết nối trạm qua HTTPS miễn là máy chủ chính đang chạy.

Trang tải dùng HTTP trên IPv4 nội bộ, mặc định cổng 8100, để trình duyệt chưa có CA truy cập được. Chỉ trang tải và bản Release tại đường dẫn ngẫu nhiên được phục vụ. Ai có liên kết và truy cập được mạng nội bộ đều có thể tải trong thời gian đó. Không mở cổng ra Internet. Khi link hết hạn, chạy lại tệp chia sẻ và dùng QR mới. Nếu đổi IP, khởi động lại máy trạm khi dây chuyền đã dừng an toàn để cấp chứng chỉ máy chủ mới. Không cần tạo APK mới nếu CA giữ nguyên.

Nếu thiết bị không truy cập được, kiểm tra Wi-Fi có cô lập thiết bị không và chính sách tường lửa trên mạng riêng cho cổng tải 8100 và cổng trạm 8099. Không tắt tường lửa. Có thể đặt `HTTM_SHARE_IP` để chọn đúng IPv4 trong mạng riêng và `HTTM_SHARE_PORT` để đổi cổng tải. Nếu dùng `TEST_SERVER_PORT`, chạy hai tệp lệnh với cùng giá trị. Luồng này dùng CA do trạm tự tạo, không dùng chứng chỉ TLS bên ngoài.

### Tạo bản cập nhật đã ký

Giữ nguyên khóa phát hành trong `mobile/android/.signing/`. Tăng `versionCode` và cập nhật `versionName` trong [app/build.gradle](android/app/build.gradle) trước mỗi bản cập nhật. Dùng tài khoản Windows đã tạo khóa. Chuẩn bị JDK 21, SDK 36, Node.js và đồng bộ Android như hướng dẫn bên dưới. Trong thư mục `mobile`, khi đã có CA công khai của trạm, chạy

```powershell
npm.cmd run apk:release
```

Lệnh tạo APK và tệp SHA-256 trong `output`. Đóng phiên chia sẻ cũ và chạy lại [chia_se_apk.bat](../chia_se_apk.bat) để phát bản mới. Thiết bị đang cài bản Release có thể cài cập nhật bằng cùng khóa. Bản thử và bản phát hành lưu phiên, địa chỉ trạm riêng.

Khóa ký [Android](https://developer.android.com/studio/publish/app-signing) nằm trong `station.p12`. Mật khẩu được bảo vệ bằng Windows DPAPI trong `password.dpapi`, gắn với hồ sơ người dùng Windows. Chép riêng hai tệp sang máy khác có thể không giải mã được mật khẩu. Cần sao lưu khóa ở nơi bảo mật trước khi đổi máy hoặc cài lại Windows. Có thể dùng lệnh dưới để tạo bản sao PKCS12 với mật khẩu mới do bạn tự nhập và lưu trong trình quản lý mật khẩu. Chạy trong `mobile`, thay đường dẫn đích bằng nơi lưu giữ ngoại tuyến, không đặt trong thư mục chia sẻ.

```powershell
$secure = Get-Content .\android\.signing\password.dpapi | ConvertTo-SecureString
try {
    $env:HTTM_APK_PASSWORD = [Net.NetworkCredential]::new('', $secure).Password
    & "$env:JAVA_HOME\bin\keytool.exe" -importkeystore -srckeystore .\android\.signing\station.p12 -srcstoretype PKCS12 -srcstorepass:env HTTM_APK_PASSWORD -srcalias station -destkeystore E:\station-backup.p12 -deststoretype PKCS12
} finally {
    Remove-Item Env:HTTM_APK_PASSWORD -ErrorAction SilentlyContinue
}
```

Chỉ với dự án mới chưa từng phát hành và chưa có khóa, dùng `npm.cmd run apk:release -- --init-key` đúng một lần. Không xóa khóa để xử lý lỗi build. Không gửi thư mục ký, tệp mật khẩu, khóa riêng CA hoặc cơ sở dữ liệu cho người cài ứng dụng.

## Cài thử trên Android

1. Chép [TramPhanLoai-debug.apk](../output/TramPhanLoai-debug.apk) sang điện thoại Android 8.0 trở lên và mở tệp để cài. Đây là bản ký thử, chỉ dùng để kiểm tra nội bộ.
2. Làm theo mục [Khởi động lần đầu](#khởi-động-lần-đầu) để chuẩn bị trạm và chứng chỉ. Cho điện thoại và máy trạm vào cùng mạng nội bộ.
3. Mở **Trạm phân loại**, quét mã ở trang **QR kết nối** trên máy trạm hoặc chọn ảnh QR. Kiểm tra địa chỉ HTTPS, bấm **Kết nối** rồi đăng nhập bằng tài khoản được cấp.

### Kết nối máy ảo Android với trạm trên cùng máy tính

Khởi động máy ảo. ADB reverse chuyển tiếp qua địa chỉ cục bộ nên cần bật đăng nhập cho mọi kết nối trước khi khởi chạy trạm. Trong PowerShell ở thư mục gốc, chạy `$env:HTTM_REQUIRE_LOGIN = '1'; .\chay_mobile.bat`. Trong cửa sổ PowerShell khác, xem tên thiết bị rồi chuyển tiếp cổng. Thay `emulator-5554` và `8099` nếu máy của bạn dùng giá trị khác.

```powershell
adb devices
adb -s emulator-5554 reverse tcp:8099 tcp:8099
adb -s emulator-5554 reverse --list
```

Trong **Trạm phân loại (Máy ảo)**, nhập `https://127.0.0.1:8099` và bấm **Kết nối**. Chạy lại lệnh `reverse` sau khi khởi động lại máy ảo nếu chuyển tiếp không còn trong danh sách. Muốn ngắt chuyển tiếp, dùng `adb -s emulator-5554 reverse --remove tcp:8099`.

Để tạo hoặc cập nhật bản máy ảo, dùng cùng môi trường JDK và SDK ở mục dưới. Sau khi đồng bộ Android và chạy trạm lần đầu để có chứng chỉ, chạy từ thư mục gốc.

```powershell
npm.cmd --prefix mobile run apk:emulator
adb -s emulator-5554 install -r output/TramPhanLoai-emulator-debug.apk
adb -s emulator-5554 shell am start -n vn.httm.phanloai.emulator/vn.httm.phanloai.MainActivity
```

Bản này cài song song với bản thường. Tại `127.0.0.1` ứng dụng chỉ tin CA công khai từ `backend/storage/mobile-private/station-ca.cer`. Các địa chỉ khác dùng CA hệ thống. Khi đổi CA của trạm, cần tạo và cài lại bản máy ảo. Đổi IP Wi-Fi không yêu cầu tạo lại nếu CA giữ nguyên. Để xem IP Wi-Fi của máy tính cho điện thoại thật, chạy `Get-NetIPAddress -InterfaceAlias 'Wi-Fi' -AddressFamily IPv4 | Select-Object -ExpandProperty IPAddress`.

### Tạo lại APK

Sau khi cài phụ thuộc bằng `npm.cmd ci` trong thư mục `mobile`, chạy `npm.cmd run apk` tại đó. Lệnh dùng JDK 21, Android SDK 36 và Gradle Wrapper của dự án để đồng bộ Android, đóng gói và ghi APK cùng tệp `.sha256` vào `output` ở thư mục gốc. Trên Windows, nếu máy chưa cấu hình JDK và SDK nhưng đã có bộ công cụ cục bộ trong `mobile/build/tools`, chạy từ thư mục `mobile` như sau.

```powershell
$tools = (Resolve-Path .\build\tools).Path
$env:JAVA_HOME = "$tools\jdk"
$env:ANDROID_HOME = "$tools\sdk"
$env:ANDROID_USER_HOME = "$tools\android-home"
$env:GRADLE_USER_HOME = "$tools\gradle-home"
npm.cmd run apk
```

Giữ cùng khóa ký thử để có thể cài đè lên bản trước. Các tệp trong `output` và bộ công cụ cục bộ không đi kèm khi tải mã từ Git.

## Chuẩn bị mã nguồn Android và iOS

Tên ứng dụng là **Trạm phân loại**. Mã định danh mặc định là `vn.httm.phanloai`. Cài [môi trường Capacitor 8](https://capacitorjs.com/docs/v8/getting-started/environment-setup) với Node.js 22 trở lên. Từ thư mục gốc của dự án chạy các lệnh sau trên Windows. Trên macOS dùng `npm` thay `npm.cmd`.

```powershell
cd mobile
npm.cmd ci
npm.cmd test
npm.cmd run sync
```

Lệnh `sync` đóng gói giao diện, đồng bộ plugin và kiểm tra tài nguyên cho cả hai nền tảng. Chạy lại sau khi sửa mã hoặc lấy bản mới từ Git. Lệnh này không tạo file cài đặt. Các thư mục `dist` và bản sao giao diện trong dự án nền tảng được tạo tự động.

| Nền tảng | Mở và chạy thử | Phát hành khi đã sẵn sàng |
| --- | --- | --- |
| Android | Cài Android Studio, JDK 21 và SDK 36. Chạy `npm.cmd run android`, đồng bộ Gradle rồi chọn điện thoại Android 8.0 trở lên. | Chọn **Build → Generate Signed Bundle / APK**. Dùng APK cho cài thử hoặc AAB cho Google Play. Giữ [khóa ký](https://developer.android.com/studio/publish/app-signing) ngoài Git. |
| iOS | Trên máy Mac có Xcode, chạy lại các lệnh chuẩn bị rồi `npm run ios`. Chờ Swift Package Manager nạp thư viện. Chọn Team trong **Signing & Capabilities**, chọn iPhone chạy iOS 15 trở lên và chạy thử. | Chọn **Product → Archive**, tiếp theo **Distribute App** để [tải lên App Store Connect](https://developer.apple.com/help/app-store-connect/manage-builds/upload-builds/). Dùng TestFlight để thử trước khi gửi duyệt. |

Trước khi phát hành, xác nhận mã định danh thuộc nhóm của bạn và cấu hình ký bằng tài khoản phát triển của nhóm. Nếu đổi mã, cập nhật [Capacitor](capacitor.config.json), Android applicationId và Bundle Identifier trong Xcode. Tăng versionCode và build number cho mỗi lần tải bản mới. Mã nguồn trên Git không kèm khóa ký, tài khoản cửa hàng, mật khẩu người dùng hoặc chứng chỉ riêng của máy trạm.

### Dùng app đã cài

1. Khởi động máy chủ bằng [chay_mobile.bat](../chay_mobile.bat). Chuẩn bị mạng và chứng chỉ theo hướng dẫn bên dưới. Dùng phiên bản máy chủ cùng mã nguồn để có API nhận diện trạm và đăng nhập ứng dụng.
2. Mở [QR kết nối](https://127.0.0.1:8099/mobile/connect) trên máy tính. Trên điện thoại bấm **Quét mã QR của trạm**, chọn ảnh QR hoặc nhập địa chỉ HTTPS. Đối chiếu địa chỉ trên hai màn hình rồi chọn **Kết nối**. Cho phép truy cập mạng nội bộ trên iOS khi được hỏi.
3. Đăng nhập. Ứng dụng lưu địa chỉ trạm và tùy chọn giao diện, thông báo trên máy. Phiên đăng nhập nằm trong bộ nhớ, hết hạn sau 8 giờ hoặc khi bị thu hồi. Đăng nhập lại sau khi hệ điều hành đóng ứng dụng. Để đổi địa chỉ, đăng xuất rồi bấm **Đổi trạm**.
4. Vào **Tài khoản → Bật thông báo** để nhận [thông báo cục bộ](https://capacitorjs.com/docs/v8/apis/local-notifications) khi có kiện mới cần kiểm tra hoặc ESP32 mất kết nối. App chỉ phát hiện sự kiện trong lúc theo dõi ở tiền cảnh. Khi thu nhỏ, app dừng đọc trạng thái và đóng camera. Khi mở lại, app tải dữ liệu mới.
5. Quản lý và chủ quản có thể xem từng khung hình camera, bật đọc QR, đánh giá lần gắp và điều khiển trong **Vận hành tay gắp**. Ảnh hiển thị có độ trễ mạng. Quan sát thiết bị trực tiếp trước khi gửi lệnh. Thoát màn hình hoặc đóng app không tự dừng dây chuyền. Nếu mất liên lạc, kiểm tra trực tiếp tại trạm. App không xếp hàng hay tự gửi lại lệnh điều khiển.
6. Chủ quản mở **Thiết lập chuyên sâu** để truy cập bảng điều khiển đầy đủ qua trình duyệt. Phiên trình duyệt tách riêng với app nên có thể cần đăng nhập lại. Khi mất mạng, dùng **Thoát phiên trên máy này** để xóa phiên cục bộ. Nếu máy chủ chưa nhận được lệnh đăng xuất, phiên phía máy chủ vẫn tồn tại tới khi hết hạn hoặc bị thu hồi.

### Vị trí các phần mã nguồn

- [src/main.js](src/main.js), [src/qr.js](src/qr.js) và [src/transport.js](src/transport.js) phụ trách ghép trạm, thông báo, camera điện thoại và HTTPS. Mã đăng nhập chỉ gửi đến trạm đã chọn, không đi theo chuyển hướng.
- [src/control.js](src/control.js) gọi các API vận hành của [máy trạm](../test_server/server.py). [mobile_view.py](../test_server/mobile_view.py) kiểm tra quyền trên máy chủ và tách phiên của app với cookie trình duyệt.
- [public/monitor.js](public/monitor.js) dùng chung cho quản lý tài khoản, thống kê, lịch sử và xử lý hàng lỗi. [scripts/build.mjs](scripts/build.mjs) ghép các phần giao diện khi build. Để đổi biểu tượng, thay hai tệp icon trong `public` và chạy `npm run assets` trước khi đồng bộ.
- [Cấu hình Android](android/app/src/main/res/xml/network_security_config.xml) cho phép CA hệ thống và [CA do người dùng cài](https://developer.android.com/privacy-and-security/security-config) để dùng trong mạng của trạm. iOS có mô tả [quyền mạng nội bộ](https://developer.apple.com/documentation/bundleresources/information-property-list/nslocalnetworkusagedescription) và camera trong [Info.plist](ios/App/App/Info.plist).

## Khởi động lần đầu

1. Dùng mạng riêng cho phép điện thoại truy cập máy tính. Chuẩn bị môi trường chạy [web của trạm](../web/README.md) và các thư viện Python trong [backend/requirements.txt](../backend/requirements.txt), gồm `cryptography`, `SQLAlchemy`, `Pillow` và `zxing-cpp`.
2. Khi trạm đã dừng vận hành, đóng server cũ rồi chạy [chay_mobile.bat](../chay_mobile.bat). Lần đầu, xem mục [Tài khoản và quyền](#tài-khoản-và-quyền) để nhận mật khẩu.
3. Thiết lập chứng chỉ theo mục dưới. Máy tính và điện thoại đều cần tin cậy chứng chỉ của trạm.
4. Trên máy tính mở [Vận hành](https://127.0.0.1:8099/) và chọn camera có hình để đọc tem. Mở [QR kết nối](https://127.0.0.1:8099/mobile/connect) ở thẻ khác. Chọn mã QR ứng với IPv4 của Wi-Fi, dùng điện thoại quét rồi đăng nhập. Mã QR chỉ chứa URL.
5. Nếu dùng `TEST_SERVER_PORT`, thay 8099 bằng cổng trong cửa sổ lệnh. Nếu địa chỉ IP thay đổi, dừng trạm an toàn và chạy lại để tạo chứng chỉ máy chủ chứa IP mới. Quét lại QR và cập nhật lối tắt. CA mặc định được giữ nguyên.

Chỉ chạy một server điều khiển tại một thời điểm. `chay_web.bat` chỉ nhận kết nối tại máy trạm. `chay_mobile.bat` cho phép kết nối qua mạng riêng. Cả hai chế độ cho phép dashboard trên máy chủ vào thẳng với toàn quyền khi mở bằng `127.0.0.1` hoặc `localhost`. App, trang `/mobile/` và máy khác vẫn phải đăng nhập qua HTTPS. Không mở cổng trạm ra Internet. Nếu điện thoại không truy cập được, kiểm tra mạng khách có cô lập thiết bị, IPv4 bằng `ipconfig` và quyền mạng riêng của Python trong Windows Firewall.

## HTTPS và chứng chỉ

**Nếu đã có chứng chỉ do đơn vị quản lý cấp**, đặt `HTTM_TLS_CERT` và `HTTM_TLS_KEY` thành đường dẫn tệp PEM chứng chỉ kèm chuỗi trung gian và khóa riêng. Khi dùng tên miền, đặt thêm `HTTM_MOBILE_HOST` bằng tên DNS không kèm giao thức hoặc cổng. Tên phải khớp chứng chỉ và phân giải được trên điện thoại. Để mở trang điều khiển tại máy tính qua cùng tên, cấu hình tên đó trỏ về địa chỉ loopback trên máy tính.

**Nếu dùng CA riêng cho mô hình**, chương trình tạo chứng chỉ máy chủ 90 ngày và CA cục bộ trong `backend/storage/mobile-private/`. Chương trình không tự cài chứng chỉ vào hệ điều hành.

- Chỉ chuyển tệp công khai `station-ca.cer` từ máy trạm qua kênh tin cậy. So khớp SHA-256 với dòng in trên máy trạm. Ví dụ trên Windows dùng `Get-FileHash .\backend\storage\mobile-private\station-ca.cer -Algorithm SHA256`. Có thể bỏ dấu hai chấm khi đối chiếu.
- Không gửi tệp `.key`, cơ sở dữ liệu hoặc cả thư mục cho người khác. Quyền tin cậy CA có phạm vi toàn thiết bị. Chỉ cài trên thiết bị thử nghiệm được phép và gỡ khi kết thúc. Nếu thiết bị do trường quản lý, nhờ quản trị viên cấp chứng chỉ phù hợp.
- Trên Windows, mở tệp chứng chỉ đã kiểm tra, chọn cài cho người dùng hiện tại vào kho **Trusted Root Certification Authorities** nếu được phép.
- Trên iPhone, cài hồ sơ chứng chỉ rồi bật tin cậy cho đúng CA trong Cài đặt chung → Giới thiệu → Cài đặt tin cậy chứng nhận. Xem [hướng dẫn Apple](https://support.apple.com/en-us/102390).
- Trên Android, tìm mục cài đặt chứng chỉ CA trong phần bảo mật và thông tin xác thực. Tên mục tùy nhà sản xuất. Xem [hướng dẫn Google](https://support.google.com/pixelphone/answer/2844832?hl=vi-VN).
- Nếu trình duyệt cảnh báo chứng chỉ, kiểm tra lại CA, ngày giờ, IP và tên miền trước khi đăng nhập. [Truy cập camera trình duyệt cần ngữ cảnh an toàn và sự đồng ý của người dùng](https://developer.mozilla.org/en-US/docs/Web/API/MediaDevices/getUserMedia).

## Tài khoản và quyền

Khi khởi tạo trạm mới, chương trình tạo 3 chủ quản (`chuquan01`–`chuquan03`), 2 quản lý (`quanly01`–`quanly02`) và 6 nhân viên (`nhanvien01`–`nhanvien06`). Khi nâng cấp, tài khoản `operator` cũ được tính vào nhóm quản lý và giữ nguyên tên cùng mật khẩu. Trạm chỉ tạo các tài khoản còn thiếu trong lần chuyển đổi đó.

Mở `backend/storage/mobile-private/ban-giao.txt` bằng tài khoản Windows đã khởi tạo trạm. Mỗi dòng ghi vai trò, tên và mật khẩu ban đầu của một tài khoản mới. Chỉ chuyển riêng từng dòng cho người tương ứng. Yêu cầu từng người vào **Tài khoản → Đổi mật khẩu cá nhân** rồi xóa tệp bàn giao. Tệp này không cập nhật khi đổi mật khẩu và không được đưa lên Git.

| Chức năng | Chủ quản | Quản lý | Nhân viên |
| --- | --- | --- | --- |
| Xem trạng thái, sản lượng, cảnh báo và lịch sử | Có | Có | Có |
| Xem ảnh tem, đọc lại mã, sửa miền và xác nhận hàng lỗi | Có | Có | Không |
| Xem camera trong tab Quan sát | Có | Có | Có |
| Chạy và dừng tự động, đánh giá lần gắp, dừng khẩn cấp | Có | Có | Không |
| Dừng băng, về HOME, mở và đóng kẹp theo góc đã lưu | Có | Có | Không |
| Thiết lập camera và UART, dạy điểm, chỉnh servo, xuất báo cáo, quản lý dữ liệu huấn luyện | Có | Không | Không |
| Tạo, đặt lại mật khẩu, đổi vai trò và khóa tài khoản khác | Có | Không | Không |

Trong app, chọn **Vận hành tay gắp** để mở bảng điều khiển di động. Trình duyệt tại `/mobile/` có liên kết mở web vận hành. Web máy tính tại `/` có đăng nhập và trang tài khoản riêng. Hai giao diện trình duyệt cùng địa chỉ máy chủ dùng chung phiên đăng nhập. App cài đặt trên điện thoại giữ phiên riêng. Chỉ gửi lệnh khi quan sát trực tiếp được khu vực hoạt động.

Chủ quản mở **Tài khoản → Quản lý tài khoản** hoặc chạy [quan_ly_mobile.bat](../quan_ly_mobile.bat). Khi thay đổi quyền, đặt mật khẩu mới dài 12–128 ký tự. Khóa tài khoản sẽ xóa mật khẩu. Mọi thay đổi làm hết hiệu lực các phiên cũ của tài khoản đó. Phải giữ ít nhất một chủ quản. Mỗi người nên dùng tài khoản riêng để nhật ký ghi đúng người xử lý.

Máy chủ kiểm tra [quyền trên từng yêu cầu](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html). Phiên đăng nhập có thời hạn 8 giờ, lưu bằng cookie Secure, HttpOnly và SameSite Strict. Đăng xuất sau khi dùng chung thiết bị. Cách lưu mật khẩu và cookie tham khảo [OWASP Password Storage](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html) và [OWASP Session Management](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html).

## Dùng trong ca làm việc

- **Tổng quan** cập nhật mỗi hai giây khi mở trang, hiển thị ESP32, băng chuyền, trạng thái quét và số lượt theo bốn miền phân loại. Chạm một miền để lọc 50 lượt gần nhất. Lượt quét là số liệu phiên hiện tại hoặc phiên gần nhất. Mở phiên mới sẽ đặt lại bộ đếm trực tiếp.
- **Quan sát** hiển thị hình trực tiếp từ camera trạm cùng trạng thái ESP32, băng chuyền, chế độ chạy và kiện gần nhất. Có thể đổi camera, tạm dừng hình hoặc xem toàn màn hình. Màn hình này không gửi lệnh điều khiển. Mọi vai trò đều xem được hình. Hình có thể lộ thông tin trên tem.
- **Đối chiếu gắp thả** lấy dữ liệu lâu dài từ các chu trình tự động. Chu trình có `SORT:DONE` và vượt qua bước xác minh khi chế độ đó yêu cầu mới được tính thành công. Mỗi lần thực hiện có mã riêng. Số lần thành công chưa gắn được với một tem được hiển thị riêng trong tổng. Đối chiếu với kiện trong khay khi nghiệm thu. Xác nhận thủ công trên điện thoại không tăng số lần thả.
- **Lịch sử** tìm theo một phần mã, ngày quét theo giờ Việt Nam và miền. Dùng Xem thêm để xem các trang cũ. Mở từng dòng để xem kết quả gắp, ảnh nếu có và các lần chỉnh sửa.
- **Hàng lỗi** tập hợp kiện hỏng, không đọc được mã hoặc chưa xác định miền. Cảnh báo hiển thị trong ứng dụng khi đang kết nối. Mở một kiện, chọn Quét bằng camera → Đọc mã, chọn ảnh tem, hoặc nhập thủ công. Kiểm tra mã và miền, thêm ghi chú rồi xác nhận. Ảnh gửi từ điện thoại chỉ dùng để giải mã. Ảnh minh chứng được lấy từ camera trạm.
- Nếu hai người cùng gửi, giao dịch đầu tiên được lưu. Người gửi sau nhận thông báo xung đột và xem lại bản mới. Nhật ký có người sửa, thời điểm, cách xử lý, mã và miền trước và sau khi sửa.
- Khi mất mạng hoặc đưa trang xuống nền, giao diện ẩn số liệu, dừng camera và kiểm tra lại khi quay lại. Không lưu lệnh chờ gửi khi mất mạng. Nếu bị ngắt trong lúc xác nhận, kiểm tra lại lịch sử trước khi thao tác tiếp.

## Dữ liệu và tích hợp

Trạm dùng bảng `parcels` trong SQLite mặc định `backend/storage/logistics.db` của backend nghiệp vụ. Các bảng `station_scans`, `station_picks`, `station_edits` lưu sự kiện quét, ảnh JPEG, chu trình và nhật ký chỉnh sửa. Tài khoản và phiên ở `backend/storage/mobile-private/accounts.db`. Ảnh trạm có thể chứa thông tin người nhận. Hạn chế quyền đọc thư mục lưu trữ và theo dõi dung lượng đĩa. Sao lưu khi trạm đã dừng.

Các khung hình lặp lại của cùng mã trong khoảng theo dõi bốn giây được gộp. Mã rời camera lâu hơn có thể tạo lượt quét mới. Khi camera đọc lại thành công cùng đối tượng, hệ thống giữ mã sự kiện ban đầu và không ghi đè quyết định đã lưu của nhân viên. Tổng thống kê gắp dựa trên từng lần gắp, không suy ra từ số lượt đọc mã.

## Thêm vào màn hình chính

Trên iPhone, dùng [Safari → Chia sẻ → Thêm vào Màn hình chính](https://support.apple.com/vi-vn/guide/iphone/iphea86e5236/ios). Trên Android, mở [menu cài ứng dụng hoặc tạo lối tắt của Chrome](https://support.google.com/chrome/answer/9658361?co=GENIE.Platform%3DAndroid&hl=vi). Máy tính vẫn cần chạy trạm và điện thoại cần kết nối mạng.

## Kiểm thử và nghiệm thu

Từ thư mục gốc, chạy `python3.11.exe -B -m pytest test_server/tests -q`. Các bài thử dùng cơ sở dữ liệu tạm. Sau khi build cả web và mobile, chạy `node mobile/tests/browser.cjs` khi đã cài Playwright, WebKit và Google Chrome. Có thể đặt `TEST_PYTHON` trỏ đến Python của dự án. [Bài thử trình duyệt](tests/browser.cjs) dùng máy chủ mô phỏng trên loopback và [mô phỏng cầu nối Capacitor](tests/native.cjs). Cần kiểm tra riêng quyền hệ điều hành, chứng chỉ, thông báo và camera trên thiết bị thật.

| Kiểm tra trên iPhone và Android thật | Kết quả cần đối chiếu |
| --- | --- |
| Cho camera trạm đọc lần lượt [12 tem](../qr) trong phiên mới | 3 Bắc, 3 Trung, 4 Nam, 2 cần kiểm tra. Mã 260111 và 260112 chờ xử lý |
| Thử đăng nhập lần lượt bằng ba vai trò | Nhân viên chỉ xem. Quản lý xử lý được lỗi và vận hành. Chủ quản có thêm thiết lập và quản lý tài khoản |
| Tắt Wi-Fi, khóa rồi mở màn hình | Không hiện số liệu cũ, tự cập nhật khi liên lạc lại được |
| Quét lại tem, từ chối quyền camera, thử chọn ảnh | Đọc được mã hợp lệ hoặc có thể chọn miền thủ công |
| Hai điện thoại cùng xử lý một kiện | Chỉ lưu một quyết định và báo xung đột ở máy còn lại |
| Đổi IP rồi khởi động lại và quét QR mới | Lịch sử vẫn còn, chứng chỉ máy chủ chứa IP mới |
| Thử chu trình gắp thực tế | Đối chiếu số lần thành công với số kiện đã thả, kiểm tra từng lượt chưa ghép mã |
