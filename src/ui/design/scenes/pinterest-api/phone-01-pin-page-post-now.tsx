import { SELECTED } from "./_fixtures";
import { PhonePinPage } from "./_parts";

export const meta = {
  title: "Post now on a phone",
  viewport: "mobile",
  description: "An approved pin's page: Post now under the status chip, the sandbox test in the details.",
};

export default function Frame() {
  return <PhonePinPage pin={SELECTED} />;
}
