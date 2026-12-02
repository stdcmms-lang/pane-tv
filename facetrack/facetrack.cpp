// facetrack: finds your eyes in the TV webcam's picture and sends their position
// to the renderer as UDP packets on localhost. Runs on the TV (ARMv7, glibc 2.28).
//
// Capture: V4L2, MJPEG at the camera's highest frame rate when it offers it
// (decoded to greyscale with the TV's own libjpeg-turbo, loaded at run time,
// optionally at 1/2 size, which is cheap), otherwise YUYV. Capturing the sensor's
// full size and decoding at half size keeps its whole field of view. Frames can be
// rotated for a camera mounted sideways.
// Detection: libfacedetection's CNN (face box plus five landmarks, two of them the eyes).
// Once a face is found, only a region around it is searched in the next frame,
// which is much faster than the whole picture; if that fails, the whole picture
// (at half size, split across the four cores) is searched again.
//
// Usage: facetrack [--port 5005] [--size 1280x800] [--half] [--rotate cw|ccw|180] [--bench]
//                  [--snapshot /tmp/face.pgm] [--preview /tmp/facetrack-preview.gray]
// --size picks the capture size (default 640x480); --half decodes MJPEG at half size.
// --fine searches the whole frame at full resolution (finds smaller, more distant faces; slower).
// --preview writes each frame at half size, 8-bit grey (atomically, via rename),
// for the renderer's camera view.
// Each packet is one JSON line:
//   {"seq":..,"capturedMs":..,"sentMs":..,"detectMs":..,"decodeMs":..,"found":true,
//    "eyeX":..,"eyeY":..,"eyeDist":..,"faceW":..,"conf":..,"width":..,"height":..,"box":[..],"eyes":[..]}
// Coordinates are pixels of the (rotated) frame; capturedMs and sentMs are CLOCK_MONOTONIC.

#include <arpa/inet.h>
#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/videodev2.h>
#include <math.h>
#include <netinet/in.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <time.h>
#include <unistd.h>

#include <algorithm>
#include <string>
#include <thread>
#include <vector>

#include "facedetectcnn.h"
#include "jpeglib.h"

static int CAPTURE_W = 640, CAPTURE_H = 480;  // what the camera sends
static int SCALE = 1;                          // MJPEG decoded at 1/SCALE size
static int DECODED_W = 640, DECODED_H = 480;   // after decoding
static int FRAME_W = 640, FRAME_H = 480;       // after rotation: what we search

static double now_ms() {
    timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000.0 + ts.tv_nsec / 1e6;
}

static void die(const char *what) {
    fprintf(stderr, "facetrack: %s: %s\n", what, strerror(errno));
    exit(1);
}

static int xioctl(int fd, unsigned long request, void *arg) {
    int r;
    do r = ioctl(fd, request, arg);
    while (r == -1 && errno == EINTR);
    return r;
}

// The TV's /dev is a fixed list that doesn't match its hardware, so find the
// uvcvideo device in sysfs and make a node for it in /tmp.
static std::string find_webcam() {
    const char *base = "/sys/class/video4linux";
    DIR *dir = opendir(base);
    if (!dir) die("opendir /sys/class/video4linux");
    std::vector<std::string> names;
    while (dirent *entry = readdir(dir)) names.push_back(entry->d_name);
    closedir(dir);
    std::sort(names.begin(), names.end());
    for (const std::string &name : names) {
        char link[256] = {0}, path[512];
        snprintf(path, sizeof path, "%s/%s/device/driver", base, name.c_str());
        if (readlink(path, link, sizeof link - 1) < 0 || !strstr(link, "uvcvideo")) continue;
        snprintf(path, sizeof path, "%s/%s/dev", base, name.c_str());
        FILE *f = fopen(path, "r");
        unsigned major = 0, minor = 0;
        if (!f || fscanf(f, "%u:%u", &major, &minor) != 2) continue;
        fclose(f);
        char node[64];
        snprintf(node, sizeof node, "/tmp/webcam-%u-%u", major, minor);
        struct stat st;
        if (stat(node, &st) != 0 && mknod(node, S_IFCHR | 0600, makedev(major, minor)) != 0) die("mknod");
        return node;
    }
    fprintf(stderr, "facetrack: no USB webcam found\n");
    exit(1);
}

// ---------- JPEG decoding with the TV's libjpeg-turbo (loaded at run time) ----------

struct Jpeg {
    struct jpeg_error_mgr *(*std_error)(struct jpeg_error_mgr *);
    void (*create)(j_decompress_ptr, int, size_t);
    void (*mem_src)(j_decompress_ptr, const unsigned char *, unsigned long);
    int (*read_header)(j_decompress_ptr, boolean);
    boolean (*start)(j_decompress_ptr);
    JDIMENSION (*read_scanlines)(j_decompress_ptr, JSAMPARRAY, JDIMENSION);
    boolean (*finish)(j_decompress_ptr);
    void (*abort_)(j_decompress_ptr);
    void (*destroy)(j_decompress_ptr);

    struct ErrorManager {
        jpeg_error_mgr pub;
        jmp_buf jump;
    } err;
    jpeg_decompress_struct info;

    static void on_error(j_common_ptr cinfo) { longjmp(((ErrorManager *)cinfo->err)->jump, 1); }
    static void on_message(j_common_ptr) {}  // corrupt-data warnings: ignore

    void load() {
        void *lib = dlopen("libjpeg.so.62", RTLD_NOW);
        if (!lib) {
            fprintf(stderr, "facetrack: %s\n", dlerror());
            exit(1);
        }
#define SYM(field, name) *(void **)&field = dlsym(lib, name); if (!field) { fprintf(stderr, "facetrack: libjpeg lacks %s\n", name); exit(1); }
        SYM(std_error, "jpeg_std_error") SYM(create, "jpeg_CreateDecompress") SYM(mem_src, "jpeg_mem_src")
        SYM(read_header, "jpeg_read_header") SYM(start, "jpeg_start_decompress") SYM(read_scanlines, "jpeg_read_scanlines")
        SYM(finish, "jpeg_finish_decompress") SYM(abort_, "jpeg_abort_decompress") SYM(destroy, "jpeg_destroy_decompress")
#undef SYM
        info.err = std_error(&err.pub);
        err.pub.error_exit = on_error;
        err.pub.output_message = on_message;
        create(&info, JPEG_LIB_VERSION, sizeof info);  // the library checks the struct size matches its own
    }

    // Decodes to 8-bit grey (the Y channel only: no colour conversion). False on a corrupt frame.
    bool decode_grey(const std::vector<unsigned char> &data, std::vector<unsigned char> &grey, int w, int h, int scale) {
        if (setjmp(err.jump)) {
            abort_(&info);
            return false;
        }
        mem_src(&info, data.data(), data.size());
        read_header(&info, TRUE);
        info.out_color_space = JCS_GRAYSCALE;
        info.dct_method = JDCT_IFAST;
        info.scale_num = 1;
        info.scale_denom = scale;  // libjpeg scales in the DCT: half size costs much less than full
        start(&info);
        if ((int)info.output_width != w / scale || (int)info.output_height != h / scale) {
            abort_(&info);
            return false;
        }
        const int ow = w / scale;
        grey.resize((size_t)ow * (h / scale));
        while (info.output_scanline < info.output_height) {
            JSAMPROW rows[8];
            int n = 0;
            for (; n < 8 && info.output_scanline + n < info.output_height; n++) rows[n] = &grey[(size_t)(info.output_scanline + n) * ow];
            read_scanlines(&info, rows, n);
        }
        finish(&info);
        return true;
    }
};

// ---------- capture ----------

struct Camera {
    int fd = -1;
    bool mjpeg = false;
    double fps = 0;
    struct Buf { void *start; size_t length; };
    std::vector<Buf> buffers;

    bool offers(unsigned fourcc) {
        for (unsigned i = 0;; i++) {
            v4l2_fmtdesc desc = {};
            desc.index = i;
            desc.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
            if (xioctl(fd, VIDIOC_ENUM_FMT, &desc) < 0) return false;
            if (desc.pixelformat == fourcc) return true;
        }
    }

    void open_and_start(const std::string &path) {
        fd = open(path.c_str(), O_RDWR | O_NONBLOCK);
        if (fd < 0) die("open webcam");
        // MJPEG usually allows far higher frame rates over USB 2 than raw YUYV.
        mjpeg = offers(V4L2_PIX_FMT_MJPEG);
        v4l2_format fmt = {};
        fmt.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
        fmt.fmt.pix.width = CAPTURE_W;
        fmt.fmt.pix.height = CAPTURE_H;
        fmt.fmt.pix.pixelformat = mjpeg ? V4L2_PIX_FMT_MJPEG : V4L2_PIX_FMT_YUYV;
        fmt.fmt.pix.field = V4L2_FIELD_NONE;
        if (xioctl(fd, VIDIOC_S_FMT, &fmt) < 0) die("VIDIOC_S_FMT");
        if ((int)fmt.fmt.pix.width != CAPTURE_W || (int)fmt.fmt.pix.height != CAPTURE_H) {
            fprintf(stderr, "facetrack: camera gave %ux%u, wanted %dx%d %s\n", fmt.fmt.pix.width, fmt.fmt.pix.height,
                    CAPTURE_W, CAPTURE_H, mjpeg ? "MJPEG" : "YUYV");
            exit(1);
        }
        v4l2_streamparm parm = {};
        parm.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
        parm.parm.capture.timeperframe.numerator = 1;
        parm.parm.capture.timeperframe.denominator = 120;  // the driver picks the fastest it supports
        xioctl(fd, VIDIOC_S_PARM, &parm);
        fps = parm.parm.capture.timeperframe.denominator / (double)std::max(1u, parm.parm.capture.timeperframe.numerator);
        // Few buffers: fewer frames waiting in the driver means fresher frames for us.
        v4l2_requestbuffers req = {};
        req.count = mjpeg ? 3 : 2;
        req.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
        req.memory = V4L2_MEMORY_MMAP;
        if (xioctl(fd, VIDIOC_REQBUFS, &req) < 0) die("VIDIOC_REQBUFS");
        for (unsigned i = 0; i < req.count; i++) {
            v4l2_buffer buf = {};
            buf.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
            buf.memory = V4L2_MEMORY_MMAP;
            buf.index = i;
            if (xioctl(fd, VIDIOC_QUERYBUF, &buf) < 0) die("VIDIOC_QUERYBUF");
            void *start = mmap(nullptr, buf.length, PROT_READ | PROT_WRITE, MAP_SHARED, fd, buf.m.offset);
            if (start == MAP_FAILED) die("mmap");
            buffers.push_back({start, buf.length});
            if (xioctl(fd, VIDIOC_QBUF, &buf) < 0) die("VIDIOC_QBUF");
        }
        v4l2_buf_type type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
        if (xioctl(fd, VIDIOC_STREAMON, &type) < 0) die("VIDIOC_STREAMON");
    }

    // Waits for a frame, then takes any newer ones already waiting, so we never
    // work on a stale picture. Returns the capture time (monotonic ms) of the one kept.
    double read_latest(std::vector<unsigned char> &data, unsigned &sequence, int &skipped) {
        double captured = read(data, sequence);
        skipped = 0;
        for (;;) {
            fd_set fds;
            FD_ZERO(&fds);
            FD_SET(fd, &fds);
            timeval tv = {0, 0};
            if (select(fd + 1, &fds, nullptr, nullptr, &tv) <= 0) return captured;
            captured = read(data, sequence);
            skipped++;
        }
    }

    // Waits for the next frame and copies it out. Returns its capture time (monotonic ms).
    double read(std::vector<unsigned char> &data, unsigned &sequence) {
        for (;;) {
            fd_set fds;
            FD_ZERO(&fds);
            FD_SET(fd, &fds);
            timeval tv = {2, 0};
            int r = select(fd + 1, &fds, nullptr, nullptr, &tv);
            if (r < 0 && errno == EINTR) continue;
            if (r <= 0) die("waiting for a frame");
            v4l2_buffer buf = {};
            buf.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
            buf.memory = V4L2_MEMORY_MMAP;
            if (xioctl(fd, VIDIOC_DQBUF, &buf) < 0) {
                if (errno == EAGAIN) continue;
                die("VIDIOC_DQBUF");
            }
            const unsigned char *bytes = (const unsigned char *)buffers[buf.index].start;
            data.assign(bytes, bytes + buf.bytesused);
            double captured = buf.timestamp.tv_sec * 1000.0 + buf.timestamp.tv_usec / 1000.0;
            sequence = buf.sequence;
            if (xioctl(fd, VIDIOC_QBUF, &buf) < 0) die("VIDIOC_QBUF");
            return captured;
        }
    }
};

// ---------- frames ----------

enum Rotation { ROTATE_NONE, ROTATE_CW, ROTATE_CCW, ROTATE_180 };

// Decoded grey image -> frame-sized grey image, rotated.
static void rotate(const std::vector<unsigned char> &in, std::vector<unsigned char> &out, Rotation rotation) {
    const int w = DECODED_W, h = DECODED_H;
    if (rotation == ROTATE_NONE) {
        out = in;
        return;
    }
    out.resize((size_t)w * h);
    if (rotation == ROTATE_180) {
        for (size_t i = 0, n = (size_t)w * h; i < n; i++) out[i] = in[n - 1 - i];
        return;
    }
    // Frame is h wide and w tall.
    for (int oy = 0; oy < w; oy++) {
        unsigned char *row = &out[(size_t)oy * h];
        for (int ox = 0; ox < h; ox++) {
            // Clockwise: the input's left column becomes the top row. Anticlockwise: its top row becomes the left column.
            int x = rotation == ROTATE_CW ? oy : w - 1 - oy;
            int y = rotation == ROTATE_CW ? h - 1 - ox : ox;
            row[ox] = in[(size_t)y * w + x];
        }
    }
}

static void yuyv_to_grey(const std::vector<unsigned char> &yuyv, std::vector<unsigned char> &grey) {
    grey.resize((size_t)CAPTURE_W * CAPTURE_H);
    for (size_t i = 0; i < grey.size(); i++) grey[i] = yuyv[i * 2];
}

// Grey -> BGR for a rectangle of the frame, resampled (nearest pixel) to out_w x out_h.
static void to_bgr(const std::vector<unsigned char> &grey, int x0, int y0, int w, int h, int out_w, int out_h,
                   std::vector<unsigned char> &bgr) {
    bgr.resize((size_t)out_w * out_h * 3);
    for (int oy = 0; oy < out_h; oy++) {
        const unsigned char *row = &grey[(size_t)(y0 + oy * h / out_h) * FRAME_W];
        unsigned char *out = &bgr[(size_t)oy * out_w * 3];
        for (int ox = 0; ox < out_w; ox++) {
            unsigned char v = row[x0 + ox * w / out_w];
            out[0] = out[1] = out[2] = v;
            out += 3;
        }
    }
}

// The whole frame at half size, for the renderer's camera view.
static void save_preview(const char *path, const std::vector<unsigned char> &grey, std::vector<unsigned char> &small) {
    int w = FRAME_W / 2, h = FRAME_H / 2;
    small.resize((size_t)w * h);
    for (int y = 0; y < h; y++)
        for (int x = 0; x < w; x++) small[(size_t)y * w + x] = grey[(size_t)(y * 2) * FRAME_W + x * 2];
    std::string tmp = std::string(path) + ".tmp";
    FILE *f = fopen(tmp.c_str(), "wb");
    if (!f) return;
    fwrite(small.data(), 1, small.size(), f);
    fclose(f);
    rename(tmp.c_str(), path);
}

static void save_pgm(const char *path, const std::vector<unsigned char> &grey) {
    FILE *f = fopen(path, "wb");
    if (!f) return;
    fprintf(f, "P5\n%d %d\n255\n", FRAME_W, FRAME_H);
    fwrite(grey.data(), 1, grey.size(), f);
    fclose(f);
}

// ---------- detection ----------

struct Face {
    bool found = false;
    int conf = 0;
    float x = 0, y = 0, w = 0, h = 0;  // face box, frame pixels (axis-aligned around the corners below)
    float eye_r_x = 0, eye_r_y = 0, eye_l_x = 0, eye_l_y = 0;
    float corners[8] = {0};  // the box as the detector saw it, rotated with the head
    float roll = 0;          // head tilt (radians), from the line between the eyes

    void finish() {
        roll = atan2f(eye_l_y - eye_r_y, eye_l_x - eye_r_x);
        float min_x = corners[0], max_x = corners[0], min_y = corners[1], max_y = corners[1];
        for (int i = 2; i < 8; i += 2) {
            min_x = std::min(min_x, corners[i]); max_x = std::max(max_x, corners[i]);
            min_y = std::min(min_y, corners[i + 1]); max_y = std::max(max_y, corners[i + 1]);
        }
        x = min_x; y = min_y; w = max_x - min_x; h = max_y - min_y;
    }
};

// Finds a face in a square of `size` frame pixels around (cx, cy), turned by `roll` first so a
// tilted head looks upright to the detector (it was trained mostly on upright faces), then maps
// the results back. Resampled to `out` x `out` pixels.
static Face search_rotated(const std::vector<unsigned char> &grey, float cx, float cy, float size, float roll,
                           int out, unsigned char *work, std::vector<unsigned char> &bgr) {
    bgr.resize((size_t)out * out * 3);
    float step = size / out, c = cosf(roll), s = sinf(roll);
    for (int oy = 0; oy < out; oy++) {
        unsigned char *row = &bgr[(size_t)oy * out * 3];
        for (int ox = 0; ox < out; ox++) {
            float u = (ox - out / 2) * step, v = (oy - out / 2) * step;
            int sx = (int)(cx + u * c - v * s), sy = (int)(cy + u * s + v * c);
            unsigned char g = (sx >= 0 && sy >= 0 && sx < FRAME_W && sy < FRAME_H) ? grey[(size_t)sy * FRAME_W + sx] : 0;
            row[0] = row[1] = row[2] = g;
            row += 3;
        }
    }
    auto back = [&](float ox, float oy, float &fx, float &fy) {
        float u = (ox - out / 2) * step, v = (oy - out / 2) * step;
        fx = cx + u * c - v * s;
        fy = cy + u * s + v * c;
    };
    int *results = facedetect_cnn(work, bgr.data(), out, out, out * 3);
    Face best;
    for (int i = 0; i < (results ? *results : 0); i++) {
        short *p = ((short *)(results + 1)) + FACEDETECTION_RESULT_STRIDE_SHORTS * i;
        if (p[0] < 50 || p[0] <= best.conf) continue;
        best.found = true;
        best.conf = p[0];
        float bx = p[1], by = p[2], bw = p[3], bh = p[4];
        back(bx, by, best.corners[0], best.corners[1]);
        back(bx + bw, by, best.corners[2], best.corners[3]);
        back(bx + bw, by + bh, best.corners[4], best.corners[5]);
        back(bx, by + bh, best.corners[6], best.corners[7]);
        back(p[5], p[6], best.eye_r_x, best.eye_r_y);
        back(p[7], p[8], best.eye_l_x, best.eye_l_y);
    }
    if (best.found) best.finish();
    return best;
}

// One detector run on a region of the frame, resampled to out_w x out_h.
// Each run needs its own work buffer and BGR buffer, so runs can go on different threads.
struct Search {
    int x0, y0, w, h, out_w, out_h;
    int min_conf = 50;  // detector confidence 0-100
    unsigned char *work;
    std::vector<unsigned char> bgr;
    Face best;

    void run(const std::vector<unsigned char> &grey) {
        to_bgr(grey, x0, y0, w, h, out_w, out_h, bgr);
        int *results = facedetect_cnn(work, bgr.data(), out_w, out_h, out_w * 3);
        float sx = (float)w / out_w, sy = (float)h / out_h;
        best = Face();
        for (int i = 0; i < (results ? *results : 0); i++) {
            short *p = ((short *)(results + 1)) + FACEDETECTION_RESULT_STRIDE_SHORTS * i;
            if (p[0] < min_conf || p[0] <= best.conf) continue;
            best.found = true;
            best.conf = p[0];
            best.x = x0 + p[1] * sx;
            best.y = y0 + p[2] * sy;
            best.w = p[3] * sx;
            best.h = p[4] * sy;
            best.eye_r_x = x0 + p[5] * sx;
            best.eye_r_y = y0 + p[6] * sy;
            best.eye_l_x = x0 + p[7] * sx;
            best.eye_l_y = y0 + p[8] * sy;
            float corners[8] = {best.x, best.y, best.x + best.w, best.y, best.x + best.w, best.y + best.h, best.x, best.y + best.h};
            std::copy(corners, corners + 8, best.corners);
        }
        if (best.found) best.finish();
    }
};

// Searching the whole frame: 2x2 overlapping tiles of the half-size picture, one per core.
// The overlap is bigger than any face we expect at living-room distances.
static Face search_whole_frame(std::vector<Search> &tiles, const std::vector<unsigned char> &grey) {
    std::vector<std::thread> threads;
    for (Search &tile : tiles) threads.emplace_back([&tile, &grey] { tile.run(grey); });
    for (std::thread &t : threads) t.join();
    Face best;
    for (Search &tile : tiles)
        if (tile.best.found && tile.best.conf > best.conf) best = tile.best;
    return best;
}

static bool FINE_SEARCH = false;

static std::vector<Search> make_tiles() {
    const int overlap = 96;  // frame pixels
    std::vector<Search> tiles;
    for (int ty = 0; ty < 2; ty++)
        for (int tx = 0; tx < 2; tx++) {
            Search tile;
            tile.w = (FRAME_W + overlap) / 2 & ~3;
            tile.h = (FRAME_H + overlap) / 2 & ~3;
            tile.x0 = tx ? FRAME_W - tile.w : 0;
            tile.y0 = ty ? FRAME_H - tile.h : 0;
            tile.out_w = FINE_SEARCH ? tile.w : tile.w / 2;
            tile.out_h = FINE_SEARCH ? tile.h : tile.h / 2;
            tile.work = (unsigned char *)malloc(FACEDETECTION_RESULT_BUFFER_SIZE);
            tile.min_conf = 80;  // a new face must be a confident one; tracking it can be looser
            tiles.push_back(tile);
        }
    return tiles;
}

int main(int argc, char **argv) {
    int port = 5005;
    bool bench = false;
    const char *snapshot = nullptr;
    const char *preview = nullptr;
    Rotation rotation = ROTATE_NONE;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--port") && i + 1 < argc) port = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--bench")) bench = true;
        else if (!strcmp(argv[i], "--snapshot") && i + 1 < argc) snapshot = argv[++i];
        else if (!strcmp(argv[i], "--preview") && i + 1 < argc) preview = argv[++i];
        else if (!strcmp(argv[i], "--size") && i + 1 < argc) sscanf(argv[++i], "%dx%d", &CAPTURE_W, &CAPTURE_H);
        else if (!strcmp(argv[i], "--half")) SCALE = 2;
        else if (!strcmp(argv[i], "--fine")) FINE_SEARCH = true;
        else if (!strcmp(argv[i], "--rotate") && i + 1 < argc) {
            const char *r = argv[++i];
            rotation = !strcmp(r, "cw") ? ROTATE_CW : !strcmp(r, "ccw") ? ROTATE_CCW : !strcmp(r, "180") ? ROTATE_180 : ROTATE_NONE;
        }
    }
    Camera camera;
    camera.open_and_start(find_webcam());
    Jpeg jpeg;
    if (camera.mjpeg) jpeg.load();
    else SCALE = 1;  // only JPEG decoding can scale
    DECODED_W = CAPTURE_W / SCALE;
    DECODED_H = CAPTURE_H / SCALE;
    FRAME_W = DECODED_W;
    FRAME_H = DECODED_H;
    if (rotation == ROTATE_CW || rotation == ROTATE_CCW) std::swap(FRAME_W, FRAME_H);
    fprintf(stderr, "facetrack: %s %dx%d at %.0f fps, frames %dx%d\n", camera.mjpeg ? "MJPEG" : "YUYV",
            CAPTURE_W, CAPTURE_H, camera.fps, FRAME_W, FRAME_H);
    int sock = socket(AF_INET, SOCK_DGRAM, 0);
    sockaddr_in to = {};
    to.sin_family = AF_INET;
    to.sin_port = htons(port);
    to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);

    std::vector<Search> tiles = make_tiles();
    Search region;
    region.work = (unsigned char *)malloc(FACEDETECTION_RESULT_BUFFER_SIZE);
    std::vector<unsigned char> raw, captured_grey, grey, preview_buf;
    {
        // The detector sets up its model on the first call; do that before any threads run.
        std::vector<unsigned char> blank(64 * 64 * 3, 0);
        facedetect_cnn(region.work, blank.data(), 64, 64, 64 * 3);
    }
    Face last;
    double last_full_search = 0;
    double stats_start = now_ms(), detect_total = 0, decode_total = 0, age_total = 0;
    int stats_frames = 0, stats_found = 0, stats_full = 0, stats_skipped = 0, stats_bad = 0;
    for (;;) {
        unsigned sequence = 0;
        int skipped = 0;
        double captured = camera.read_latest(raw, sequence, skipped);
        stats_skipped += skipped;
        // Nobody in view: a whole-frame search uses all four cores, so only try 4 times a second
        // and leave the CPU to the renderer in between.
        if (!last.found && now_ms() - last_full_search < 250) continue;
        double started = now_ms();
        if (camera.mjpeg) {
            if (!jpeg.decode_grey(raw, captured_grey, CAPTURE_W, CAPTURE_H, SCALE)) {
                stats_bad++;
                continue;
            }
        } else {
            yuyv_to_grey(raw, captured_grey);
        }
        rotate(captured_grey, grey, rotation);
        double decoded = now_ms();
        if (snapshot) {
            save_pgm(snapshot, grey);
            fprintf(stderr, "facetrack: saved %s\n", snapshot);
            snapshot = nullptr;
        }
        Face face;
        bool full = true;
        if (last.found) {
            // Search a square 2.5x the last face, resampled to 112 px so the face is ~45 px (big
            // enough for good eye landmarks, small enough to be quick), and turned by the head's
            // last tilt so the detector sees it upright. If that misses, try it untilted.
            float cx = 0, cy = 0;
            for (int i = 0; i < 8; i += 2) { cx += last.corners[i] / 4; cy += last.corners[i + 1] / 4; }
            float size = std::max(std::max(last.w, last.h) * 2.5f, 48.0f);
            int out = std::min(112, std::max(48, (int)size)) & ~1;
            face = search_rotated(grey, cx, cy, size, last.roll, out, region.work, region.bgr);
            if (!face.found && fabsf(last.roll) > 0.15f) face = search_rotated(grey, cx, cy, size, 0, out, region.work, region.bgr);
            full = false;
        }
        if (!face.found) {
            face = search_whole_frame(tiles, grey);
            full = true;
            last_full_search = now_ms();
        }
        last = face;
        if (preview) save_preview(preview, grey, preview_buf);
        double sent = now_ms();
        double detect_ms = sent - decoded, decode_ms = decoded - started;

        char packet[800];
        int n;
        if (face.found) {
            float ex = (face.eye_r_x + face.eye_l_x) / 2, ey = (face.eye_r_y + face.eye_l_y) / 2;
            float dx = face.eye_l_x - face.eye_r_x, dy = face.eye_l_y - face.eye_r_y;
            n = snprintf(packet, sizeof packet,
                         "{\"seq\":%u,\"capturedMs\":%.1f,\"sentMs\":%.1f,\"detectMs\":%.1f,\"decodeMs\":%.1f,\"found\":true,"
                         "\"full\":%s,\"eyeX\":%.1f,\"eyeY\":%.1f,\"eyeDist\":%.2f,\"faceW\":%.0f,\"conf\":%d,\"width\":%d,\"height\":%d,"
                         "\"box\":[%.0f,%.0f,%.0f,%.0f],\"eyes\":[%.1f,%.1f,%.1f,%.1f],\"roll\":%.1f,"
                         "\"corners\":[%.0f,%.0f,%.0f,%.0f,%.0f,%.0f,%.0f,%.0f]}\n",
                         sequence, captured, sent, detect_ms, decode_ms, full ? "true" : "false", ex, ey, sqrtf(dx * dx + dy * dy),
                         face.w, face.conf, FRAME_W, FRAME_H, face.x, face.y, face.w, face.h,
                         face.eye_r_x, face.eye_r_y, face.eye_l_x, face.eye_l_y, face.roll * 57.2958f,
                         face.corners[0], face.corners[1], face.corners[2], face.corners[3],
                         face.corners[4], face.corners[5], face.corners[6], face.corners[7]);
        } else {
            n = snprintf(packet, sizeof packet,
                         "{\"seq\":%u,\"capturedMs\":%.1f,\"sentMs\":%.1f,\"detectMs\":%.1f,\"decodeMs\":%.1f,\"found\":false,"
                         "\"width\":%d,\"height\":%d}\n",
                         sequence, captured, sent, detect_ms, decode_ms, FRAME_W, FRAME_H);
        }
        sendto(sock, packet, n, 0, (sockaddr *)&to, sizeof to);

        stats_frames++;
        stats_found += face.found;
        stats_full += full;
        detect_total += detect_ms;
        decode_total += decode_ms;
        age_total += sent - captured;
        if (bench && sent - stats_start >= 2000) {
            fprintf(stderr, "%.1f fps, found %d/%d, whole-frame searches %d, skipped %d old frames, %d bad, decode %.1f ms, "
                            "detect %.1f ms, capture->sent %.1f ms",
                    stats_frames * 1000.0 / (sent - stats_start), stats_found, stats_frames, stats_full, stats_skipped, stats_bad,
                    decode_total / stats_frames, detect_total / stats_frames, age_total / stats_frames);
            if (face.found) fprintf(stderr, "  eyes at (%.0f, %.0f), %.1f px apart, conf %d",
                                    (face.eye_r_x + face.eye_l_x) / 2, (face.eye_r_y + face.eye_l_y) / 2,
                                    face.eye_l_x - face.eye_r_x, face.conf);
            fprintf(stderr, "\n");
            stats_start = sent;
            stats_frames = stats_found = stats_full = stats_skipped = stats_bad = 0;
            detect_total = decode_total = age_total = 0;
        }
    }
}
