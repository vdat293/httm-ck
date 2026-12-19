# Dạy tay gắp cho mô hình kẹp đen

Làm trên web `test_server`, theo đúng thứ tự dưới đây. Mục tiêu: tay gắp vật trụ đường kính khoảng 4 cm trên băng và thả vào 4 khay `BAC`, `TRUNG`, `NAM`, `ERROR`.

## Trước khi bắt đầu

- Đã nạp firmware bằng `chay_nap_thu_cam_bien.bat`. Dòng **Kênh servo** phải là `MAP:0,1,2,3,7,5 (đúng)`: giắc servo 4 (xoay kẹp) ở kênh 7, kênh 4 và 6 để trống.
- HOME là tư thế tay đứng gần thẳng. Chừa trống phía trên và phía sau tay, vì phần đầu có thể vung qua đó khi về HOME.
- Các khớp nối dây servo gần đế đã cắm chặt và buộc gọn, còn đủ độ chùng để tay xoay.
- Camera, băng, tay và 4 khay đã cố định. Xê dịch bất kỳ thứ nào thì phải dạy lại phần liên quan.
- Đầu kẹp không chạm được vào camera ở mọi tư thế sẽ dùng.
- Muốn phân loại theo mã, máy cần có thư viện `zxing-cpp`. Nếu chưa có, vẫn dạy được tư thế và thử bằng cách chọn khay bằng tay.
- Một người luôn đứng cạnh công tắc nguồn servo. Nút **Dừng khẩn cấp · E-STOP** ở đầu trang dừng chuyển động, nhưng servo vẫn giữ lực.

## 1. Mở web và kết nối

1. Đỡ tay, để nguồn servo **TẮT**. Mạch servo có thể còn giữ xung cũ, nên đừng tự bật nguồn trước bước 2.
2. Chạy `chay_thu_home.bat`. File xóa xung cũ, nhắc lúc bật nguồn servo, rồi đưa từng khớp về HOME. Trước khi bật nguồn và trước mỗi khớp, đỡ cả tay **thẳng đứng**; nếu tay đang gập, phần đầu có thể bật mạnh ra sau. Chỉ làm tiếp khi mọi khớp đạt và tay tự đứng vững.
3. **Giữ nguồn servo bật**, đóng cửa sổ đó. COM6 chỉ dùng được cho một chương trình.
4. Chạy `chay_test_server.bat`, [đăng nhập bằng tài khoản chủ quản](https://127.0.0.1:8099/mobile/) rồi chọn **Vận hành tay gắp → Thiết lập**. Nếu góc trên chưa báo đã kết nối, chọn `COM6` rồi bấm **Kết nối**.
5. Ở **Bước 4 · Cánh tay 6 DOF và kẹp**, kiểm tra các góc gần `77, 77, 100, 78, 90, 90`.

Đừng gửi `ARM:RELEASE` khi nguồn servo đang bật: tay sẽ mất lực và đổ xuống. Mỗi lần tắt nguồn servo, làm lại từ bước 1.

## 2. Gán hai camera (Bước 1)

Không cần đổi **Nguồn hình**. Chọn camera nhìn **đầu băng nơi tay gắp** ở ô **Camera** của Bước 2; Bước 5 và chế độ tự động dùng theo ô đó.

| Chiều hàng | Chỗ gắp | Chọn ở Bước 2 |
| :--- | :--- | :--- |
| A sang B | Đầu B, cạnh 4 ô khay | **Camera 2 (Slot 1)**, camera trên cột gỗ |
| B sang A | Đầu A, cạnh hộp nguồn | **Camera 1 (Slot 0)**, camera trên khung ống trắng |

Bảng trên đúng với thứ tự nguồn hình lúc web vừa khởi động. Nếu đã đổi **Nguồn hình**, chọn ô đang hiện đầu băng nơi tay gắp. Khi đã lưu ít nhất một điểm gắp, web khởi động lại sẽ tự đặt camera của điểm đó vào ô Camera 1; chưa có điểm nào thì nguồn hình trở về thứ tự cũ. Mỗi lần tải lại trang, ô này trở về Camera 1, nên phải chọn lại. Từ đây, "Camera gắp" là camera đã chọn.

Web tự lấy hai camera đầu tiên mà Windows báo, nên có thể hiện nhầm camera của laptop. Chọn lại ở ô **Nguồn hình** nếu sai hoặc bị ngược. Để nhận ra, đưa tay trước từng camera.

Camera gắp phải thấy trọn vùng gắp trên băng, cả hai mép băng và một khoảng trống quanh vật. Vùng gắp là chỗ kẹp với tới được, gần cuối đường hàng chạy. Chốt chiều băng trước khi siết camera. Khi tay ở `transit`, tay không được nằm trong hình.

Điểm đã dạy gắn với số thứ tự camera của Windows. Giữ nguyên cổng USB. Sau mỗi lần cắm lại hoặc khởi động máy, kiểm tra hai hình còn đúng chỗ trước khi cho tay chạy.

## 3. Chụp nền trống (Bước 2)

1. Ở **Bước 3**, bấm **Dừng băng chuyền** và chờ trạng thái `STOPPED`.
2. Lấy hết vật trên băng. Dùng Bước 4 đưa tay ra khỏi hình Camera gắp.
3. Ở **Bước 2 · Tách nền và định vị vật**, chọn Camera gắp, bấm **Tự nhận vùng băng chuyền**. Khung xanh dương phải ôm mặt băng.
4. Đặt một vật vào, bấm **Thử định vị**. Khung xanh lá phải ôm vật, dấu cộng vàng nằm ở giữa. Thử cả vật tím và vật trắng.

Chụp lại nền khi ánh sáng thay đổi nhiều.

## 4. Đổi px sang mm (không bắt buộc)

Cách dạy điểm mẫu ở mục 7 **không cần** bước này. Nó chỉ giúp web hiện tọa độ mm. Chế độ gắp **4 mốc mm** cần thêm các tư thế mà web hiện chưa có nút để dạy, nên chưa dùng được.

Nếu muốn làm: mở **Hiệu chuẩn 4 mốc để đổi px → mm**, bấm **Chọn 4 mốc trên ảnh**, chọn bốn góc của một hình chữ nhật đã đo theo thứ tự gốc, +X, góc đối diện, +Y. Nhập **Rộng X**, **Sâu Y**, rồi bấm **Lưu hiệu chuẩn**. Để đúng với tâm nắp, đặt hình chữ nhật ngang độ cao mặt trên của vật.

**Lấy tâm mặt nắp sáng** trong khung này chỉ áp dụng cho tọa độ mm. Bật nó khi camera nhìn nghiêng và thấy cả thân vật.

## 5. Dạy độ mở và đóng kẹp (Bước 4)

1. Đặt một vật vào giữa hai ngàm. Mở **Dạy góc mở và góc đóng**.
2. Bấm **−3°** hoặc **+3°** tới khi khe kẹp rộng hơn vật khoảng 1 cm mỗi bên (gần 6 cm), rồi bấm **Lưu góc mở**.
3. Nhích tới khi ngàm vừa giữ được vật, rồi bấm **Lưu góc đóng**. Đừng siết thêm: servo bị kẹt sẽ nóng và có thể hỏng.
4. Thử **Mở kẹp** và **Đóng kẹp**, nhấc nhẹ vật để kiểm tra.

## 6. Lưu tư thế trung chuyển và kẹp đóng (Bước 5)

Mở **Dạy tư thế trung chuyển, kẹp đóng & 4 khay thả**. Dùng các nút ở Bước 4 đưa tay tới tư thế, rồi bấm **Lưu góc hiện tại** ở đúng dòng.

1. `transit`: tay nâng cao, **nằm ngoài hình Camera gắp**, từ đó đi được tới băng và cả 4 khay mà không vướng. Bấm **Mở kẹp** trước khi lưu, vì chu trình lấy độ mở kẹp từ tư thế này.
2. `closed`: bấm **Đóng kẹp** khi đang giữ vật, rồi lưu. Chu trình chỉ lấy góc kẹp ở dòng này.

## 7. Dạy điểm gắp (Bước 5)

Cách này lưu góc từng khớp, không cần đo XYZ hay hiệu chuẩn mm.

**Thử nhỏ trước:** dạy 1 điểm gắp và 1 khay (`BAC`, mục 8), rồi chạy thử một chu trình theo mục 9. Đặt vật đúng chỗ đã dạy. Khi chạy đúng mới dạy các điểm và khay còn lại.

Cần ít nhất 3 điểm không thẳng hàng. Nên dạy 5: bốn góc vùng gắp và một điểm giữa. Tay chỉ gắp chắc chắn khi tâm vật nằm **bên trong** vùng nối các điểm.

Với mỗi điểm:

1. Bấm **Đi tới** ở dòng `transit` để tay ra khỏi hình.
2. Đặt một vật lên băng, bấm **Chụp vật**. Từ đây không chạm vào vật.
3. Mở kẹp. Nhích từng khớp ở Bước 4 tới ngay trên vật, cách mặt trên khoảng 4–5 cm. Bấm **Lưu tư thế phía trên**.
4. Hạ dần với bước 2° tới khi hai ngàm ở hai bên thân vật, không chạm băng. Bấm **Lưu điểm gắp và ảnh**.
5. Nâng tay thẳng lên trước, rồi mới về `transit`.

Bản nháp hết hạn sau 30 phút. Giữ hướng xoay kẹp gần giống nhau ở mọi điểm. Nếu vật bị đẩy lệch khi hạ kẹp, bấm **Hủy nháp đang dạy** và làm lại điểm đó.

Khi đủ điểm, đặt vật ở chỗ mới trong vùng và bấm **Xem trước nội suy**. Các góc phải nằm giữa góc của những điểm xung quanh.

## 8. Dạy 4 khay thả (Bước 5)

Bốn khay là bốn ô vẽ xanh bên phải tay, đếm từ mép bàn phía người đứng lên phía băng. Xem `output/huong_dan/vi_tri_4_khay.jpg`.

| Ô | Khay |
| :--- | :--- |
| 1 (dưới cùng) | `BAC` |
| 2 | `TRUNG` |
| 3 | `NAM` |
| 4 (gần băng nhất) | `ERROR` |

Hiện chưa có giỏ. Dạy theo tâm từng ô, và để `above` cao hơn thành giỏ dự định dùng ít nhất 5 cm. Khi đặt giỏ thật, đi chậm kiểm tra lại cả `above` và `down` của từng khay, dạy lại nếu kẹp hoặc vật chạm giỏ.

Với từng khay, lưu hai dòng:

| Dòng | Tư thế |
| :--- | :--- |
| `BAC_above`, `TRUNG_above`, `NAM_above`, `ERROR_above` | Giữ vật phía trên khay, cao hơn thành khay |
| `BAC_down`, `TRUNG_down`, `NAM_down`, `ERROR_down` | Hạ vật gần đáy khay, còn chỗ để mở ngàm |

Chu trình đi thẳng từ `transit` tới `above`, nên cả đoạn đó phải cao hơn băng, dây và mọi giỏ. Nhích lên cao trước, xoay đế sau, rồi mới hạ. Khi hạ, đừng để ngàm hoặc vật chạm bàn.

Hai tư thế của cùng một khay phải khác nhau. Sau khi lưu, kiểm tra đường đi bằng **Đi tới** theo thứ tự `transit` → `above` → `down` → `above` → `transit`. Đừng đi thẳng từ khay này sang khay khác. Bộ đếm phải đạt **10/10**.

## 9. Chạy thử

Trong **Test gắp thả**, chọn **Nguồn gắp: Điểm mẫu (Bước 5)**. Để trống **Tâm nắp sáng** và **Xoay S4 theo OBB**: điểm mẫu được dạy theo tâm cả vật, và vật tròn không cần xoay kẹp.

1. Đưa tay về `transit`, đặt một vật trong vùng đã dạy.
2. Chọn **Khay đích** bằng tay, ví dụ `BAC`. Bấm **Xem trước quỹ đạo (Dry-run)** và đọc bảng góc.
3. Chạy lần đầu **không có vật thật nặng hay dễ vỡ**, một người đứng cạnh công tắc nguồn servo, không đưa tay vào vùng cánh tay. Bấm **Chạy test gắp thả 1 chu trình**. Thử lần lượt từng khay.
4. Khi bốn khay đều đúng và máy đọc được mã, đổi **Khay đích** sang **Tự động theo mã**. Mã không đọc được sẽ vào khay `ERROR`.
5. Cuối cùng mới thử **Thử dừng băng chuyền bằng camera**, rồi **Bật gắp thả tự động** với tốc độ băng thấp. Băng dừng khi Camera gắp thấy trọn vật; hai cảm biến chỉ báo trạng thái, không dừng băng.

## Khi gặp lỗi

| Web báo | Cách xử lý |
| :--- | :--- |
| Chưa biết tư thế tay | Tắt nguồn servo, đóng web và làm lại mục 1 |
| Tâm vật nằm ngoài vùng các điểm đã dạy | Dạy thêm điểm ở chỗ đó |
| Thấy nhiều vật hoặc ảnh đã thay đổi | Để một vật, đưa tay ra khỏi hình, chụp lại nền |
| Cần ít nhất 3 điểm cùng Camera 1 | Kiểm tra camera có bị đổi số sau khi cắm lại USB |
| Cánh tay cần ở đúng tư thế trung chuyển | Bấm **Đi tới** ở dòng `transit` |
