// Resident V1. File mode is for fixed test fixtures. Pipe mode never saves text or audio.
#include <chrono>
#include <unistd.h>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <mutex>
#include <regex>
#include <string>
#include <vector>
#include "rockx.h"
#include "rockx_builder.h"
#include "rockx_module.h"

using Clock = std::chrono::steady_clock;
static std::mutex guard;
static std::condition_variable ready;
static std::vector<int16_t> pcm;
static Clock::time_point first, end_time;
static bool done = false, waiting = false, malformed = false;
static int blocks = 0;
static int channel = -1;
static void send_all(const void *p, size_t n) {
    auto src = static_cast<const char*>(p);
    while (n) {
        auto ret = write(channel,src,n);
        if (ret<=0) std::_Exit(3);
        src += ret;
        n -= ret;
    }
}
static void header(int32_t n) { send_all(&n,sizeof(n)); }

static double elapsed(Clock::time_point t, Clock::time_point base) {
    return std::chrono::duration<double, std::milli>(t-base).count();
}

static void append(const int16_t* src, int count, bool last, void*) {
    auto now = Clock::now();
    std::lock_guard<std::mutex> lock(guard);
    if (!waiting || done || count < 0 || (count && !src) || pcm.size()+count > 24000*15) {
        malformed = true;
    } else if (count) {
        if (pcm.empty()) first = now;
        pcm.insert(pcm.end(), src, src+count);
        ++blocks;
        if (channel>=0) {
            header(count);
            send_all(src,count*sizeof(int16_t));
        }
    }
    if (last) {
        done = true;
        end_time = now;
    }
    ready.notify_all();
}

static void completion(RockXHandle, RockXOutput*, void*) {}

static void check(bool ok, const char *where) {
    if (!ok) {
        std::fprintf(stderr, "V1_FAIL %s\n", where);
        std::fflush(stderr);
        std::_Exit(2);
    }
}

int main(int argc, char **argv) {
    if (argc==3 && std::string(argv[1])=="--pipe") {
        channel = std::stoi(argv[2]);
        check(channel>2, "bad pipe");
    } else check(argc==2 && std::string(argv[1])!="--pipe", "expected output directory");
    const auto init = Clock::now();
    auto h = RockXCreate();
    check(h != nullptr, "create");
    check(!RockXSetParamString(h, nullptr, ROCKX_KEY_MODULE_NAME, "RKTTSPipelineV1", 0), "module");
    check(!RockXSetParamString(h, nullptr, ROCKX_KEY_DATA_PATH, "./data", 0), "data");
    check(!RockXSetParamString(h, nullptr, ROCKX_KEY_AUTH_CONFIG, "./demo/rockx_auth_config.json", 0), "config");
    check(!RockXSetParamPointer(h, "RKTTSPipelineV1", "RKTTSPipelineV1Callback",
                                reinterpret_cast<void*>(append), 0, nullptr), "callback");
    check(!RockXInit(h), "init");
    const char *outputs[] = {"wav_data"};
    check(!RockXSetOutputInfo(h, "out", outputs, 1, completion, ROCKX_CALLBACK_ON_SCHED_THREAD, nullptr), "output");
    std::printf("V1_INIT %.2f\n", elapsed(Clock::now(), init));
    std::fflush(stdout);
    std::string row;
    if (channel>=0) header(-1);
    bool any = false;
    std::string text_value;
    while (std::getline(std::cin, row)) {
        auto cut = row.find('\t');
        auto name = row.substr(0,cut);
        check(cut != std::string::npos && std::regex_match(name,std::regex("[a-z0-9_]{1,32}"))
              && cut+1 < row.size() && row.size() < 512, "fixture");
        text_value = row.substr(cut+1);
        any = true;
        auto *input = RockXInputCreate(h);
        check(input != nullptr, "input");
        auto *text = RockXInputGetPacketAt(input,0);
        auto *speed = RockXInputGetPacketAt(input,1);
        check(text && speed, "packets");
        check(RockXPacketSetString(text,text_value.c_str(),0)>=0, "text");
        check(RockXPacketSetFloat(speed,1.0f)>=0, "speed");
        {
            std::lock_guard<std::mutex> lock(guard);
            check(!malformed && !waiting, "stray callback");
            waiting = true;
            done = false;
            blocks = 0;
            pcm.clear();
        }
        const auto start = Clock::now();
        check(!RockXProcessAsync(h,input,nullptr), "submit");
        std::unique_lock<std::mutex> lock(guard);
        check(ready.wait_for(lock,std::chrono::seconds(15),[]{return done || malformed;}), "timeout");
        check(!malformed && !pcm.empty() && first>=start && end_time>=first, "audio");
        waiting = false;
        if (channel>=0) {
            header(0);
            continue;
        }
        std::ofstream out(std::string(argv[1])+"/"+name+".pcm",std::ios::binary);
        out.write(reinterpret_cast<const char*>(pcm.data()),pcm.size()*sizeof(int16_t));
        out.close();
        check(out.good(), "write");
        std::printf("V1_OK %s %zu %d %.3f %.3f\n",name.c_str(),pcm.size(),blocks,
                    elapsed(first,start),elapsed(end_time,start));
        std::fflush(stdout);
    }
    check(any || channel>=0, "no fixtures");
    check(!RockXDestroy(h), "destroy");
    std::puts("V1_DONE");
}
