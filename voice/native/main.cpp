// Private line-delimited JSON pipe. Only the host can dispatch Matter actions.
#include "giga_edge/lib/runtime_manager/runtime_manager.h"
#include "giga_edge/modules/assistant_core/contracts/types.h"
#include "giga_edge/nodes/registration.h"
#include <nlohmann/json.hpp>
#include <iostream>
#include <string>

using namespace giga_edge;
using json = nlohmann::json;

static json generate(Runtime& runtime, const json& input, unsigned long id) {
  AssistantRequest request;
  request.kind = AssistantRequestKind::GENERATE;
  request.request_id = std::to_string(id);
  request.messages.push_back({MessageRole::SYSTEM, ""});
  request.messages.push_back({MessageRole::SCENE, input.at("scene").get<std::string>()});
  for (const auto& turn : input.at("history")) {
    request.messages.push_back({MessageRole::USER, turn.at("text").get<std::string>()});
    request.messages.push_back({MessageRole::ASSISTANT, turn.at("result").get<std::string>()});
  }
  request.messages.push_back({MessageRole::USER, input.at("text").get<std::string>()});

  json calls = json::array();
  std::string text;
  bool complete = false;
  auto subscription = runtime.Subscribe<AssistantChunk>({}, "chunks", [&](const AssistantChunk& c, const std::any&) {
    if (auto delta = ChunkText(c)) {
      text += delta->text;
    }
    if (auto call = ChunkToolCall(c)) {
      calls.push_back({{"name", call->name}, {"arguments", json::parse(call->arguments_json)}});
    }
    if (c.meta.is_final) {
      auto reason = c.meta.finish_reason;
      complete = c.meta.status == AssistantStatus::OK && (reason == StreamFinishReason::EOS ||
        reason == StreamFinishReason::STOP_SEQUENCE || reason == StreamFinishReason::COMPLETED);
    }
  });
  // The single-node synchronous graph has zero background threads. Push drains the node loop.
  runtime.Push({}, "request", std::move(request), {});
  runtime.Unsubscribe(subscription);
  if (!complete) return {{"error", "incomplete_generation"}};
  return {{"calls", calls}, {"text", text}};
}

int main(int argc, char** argv) {
  if (argc != 2) return 2;
  // Keep SDK diagnostics off the protocol stream.
  std::ostream protocol(std::cout.rdbuf());
  std::cout.rdbuf(std::cerr.rdbuf());
  try {
    EnsureNodesRegistered();
    RuntimePart core{"core", ModelFileData{argv[1]}, {{CORE_VERSION_NAME, {"config.yaml"}}}};
    RuntimeManager manager(core);
    auto runtime = manager.Model();
    runtime->SetInputs({"request"});
    protocol << "{\"ready\":true}" << std::endl;
    unsigned long id = 0;
    for (std::string line; std::getline(std::cin, line);) {
      protocol << generate(*runtime, json::parse(line), ++id).dump(-1, ' ', false, json::error_handler_t::replace)
               << std::endl;
    }
  } catch (const std::exception& e) {
    std::cerr << "GigaEdge worker: " << e.what() << std::endl;
    return 1;
  }
}
